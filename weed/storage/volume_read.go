package storage

import (
	"fmt"
	"io"
	"time"

	"github.com/seaweedfs/seaweedfs/weed/util/mem"

	"github.com/seaweedfs/seaweedfs/weed/glog"
	"github.com/seaweedfs/seaweedfs/weed/stats"
	"github.com/seaweedfs/seaweedfs/weed/storage/backend"
	"github.com/seaweedfs/seaweedfs/weed/storage/needle"
	"github.com/seaweedfs/seaweedfs/weed/storage/super_block"
	. "github.com/seaweedfs/seaweedfs/weed/storage/types"
)

const PagedReadLimit = 1024 * 1024

// NeedleComputeRegion describes the exact payload range inside a volume data
// file that a CSD/near-storage compute engine should scan. SeaweedFS only
// reads the needle metadata (never the payload) to build this descriptor.
type NeedleComputeRegion struct {
	DataFile   string
	DataOffset int64
	DataSize   int64
	Cookie     Cookie

	// Aligned read window for O_DIRECT-capable near-storage engines.
	// DataOffset is needleOffset + NeedleHeaderSize + DataSizeSize (+20) and the
	// needle payload is not padded, so a device-side O_DIRECT read of
	// [DataOffset, DataOffset+DataSize) is almost never possible. ReadOffset /
	// ReadSize describe the enclosing aligned window that the device can read
	// with O_DIRECT, and PayloadShift is how many leading bytes of that window
	// belong to the needle header or to the preceding needle.
	ReadOffset   int64
	ReadSize     int64
	PayloadShift int64

	// LastModified is the needle's own modification time as recorded in the
	// needle meta area. Together with the needle identity it lets a replica
	// report which data version it actually served (M2).
	LastModified int64

	// Generation is the data file generation this region belongs to (M3).
	Generation uint64
}

// CSDReadAlignment is the read granularity a near-storage engine needs in order
// to use O_DIRECT on a volume data file. 512 bytes matches the logical block
// size of the NVMe devices used in this work.
const CSDReadAlignment = 512

// ComputeAlignedWindow returns the smallest CSDReadAlignment-aligned window
// [readOffset, readOffset+readSize) that fully contains the payload range
// [dataOffset, dataOffset+dataSize), together with the payload byte shift inside
// that window.
//
// A device that reads the aligned window must skip payloadShift bytes before
// packing the payload, otherwise the uint64 packing alignment of the sum would
// change and the result would silently differ from a payload-aligned read.
func ComputeAlignedWindow(dataOffset, dataSize int64) (readOffset, readSize, payloadShift int64) {
	if dataSize <= 0 {
		return dataOffset, 0, 0
	}
	payloadShift = dataOffset % CSDReadAlignment
	if payloadShift < 0 {
		payloadShift += CSDReadAlignment
	}
	readOffset = dataOffset - payloadShift
	span := payloadShift + dataSize
	readSize = span
	if remainder := span % CSDReadAlignment; remainder != 0 {
		readSize = span + (CSDReadAlignment - remainder)
	}
	return readOffset, readSize, payloadShift
}

// NeedleComputeRegion resolves the payload range for needle n without reading
// the payload into memory. It returns supported=false for cases the CSD path
// must not serve (missing/deleted needle, legacy version, compression or
// chunked manifest) so callers can fall back to the existing script path.
func (v *Volume) NeedleComputeRegion(n *needle.Needle) (region NeedleComputeRegion, supported bool, err error) {
	return v.needleComputeRegion(n, true)
}

// NeedleComputeRegionWithoutVersioning is the E10 versioning ablation. It uses
// the live .dat path and does not create a retained hard link or note version
// use; the caller also skips the version lease and snapshot token.
func (v *Volume) NeedleComputeRegionWithoutVersioning(n *needle.Needle) (region NeedleComputeRegion, supported bool, err error) {
	return v.needleComputeRegion(n, false)
}

func (v *Volume) needleComputeRegion(n *needle.Needle, retainVersion bool) (region NeedleComputeRegion, supported bool, err error) {
	if n == nil {
		return region, false, nil
	}
	v.dataFileAccessLock.RLock()
	defer v.dataFileAccessLock.RUnlock()

	if v.nm == nil {
		return region, false, ErrorNotFound
	}
	nv, ok := v.nm.Get(n.Id)
	if !ok || nv.Offset.IsZero() {
		return region, false, ErrorNotFound
	}
	readSize := nv.Size
	if readSize.IsDeleted() {
		return region, false, ErrorDeleted
	}
	if readSize == 0 {
		return region, false, nil
	}
	if v.Version() < needle.Version2 {
		// The on-disk layout predates the v2 DataSize field; keep the CPU path.
		return region, false, fmt.Errorf("csd unsupported: legacy volume version %d", v.Version())
	}

	actualOffset := nv.Offset.ToActualOffset()
	if err := n.ReadNeedleMeta(v.DataBackend, actualOffset, readSize, v.Version()); err != nil {
		if err == needle.ErrorSizeMismatch && OffsetSize == 4 {
			if err = n.ReadNeedleMeta(v.DataBackend, actualOffset+int64(MaxPossibleVolumeSize), readSize, v.Version()); err != nil {
				return region, false, err
			}
		} else {
			return region, false, err
		}
	}
	if n.IsCompressed() {
		return region, false, fmt.Errorf("csd unsupported: needle %d compressed", n.Id)
	}
	if n.IsChunkedManifest() {
		return region, false, fmt.Errorf("csd unsupported: needle %d chunked manifest", n.Id)
	}
	region = NeedleComputeRegion{
		DataFile:   v.DataBackend.Name(),
		DataOffset: actualOffset + NeedleHeaderSize + DataSizeSize,
		DataSize:   int64(n.DataSize),
		Cookie:     n.Cookie,
	}
	region.ReadOffset, region.ReadSize, region.PayloadShift =
		ComputeAlignedWindow(region.DataOffset, region.DataSize)
	region.LastModified = int64(n.LastModified)
	region.Generation = v.CurrentDataGeneration()

	// M3: hand the device a **retained version** of the data file instead of the
	// live path. The hard link keeps the pre-compaction inode readable, so a
	// compaction that happens while this request is in flight cannot change what
	// the device reads. Falls back to the live path if the link cannot be made.
	if retainVersion {
		if versionPath, linkErr := v.ensureVersionLink(); linkErr == nil {
			region.DataFile = versionPath
			v.noteVersionUse(region.Generation)
		} else {
			glog.V(1).Infof("volume %d: compute region keeps the live data file: %v", v.Id, linkErr)
		}
	}
	return region, true, nil
}

// read fills in Needle content by looking up n.Id from NeedleMapper
func (v *Volume) readNeedle(n *needle.Needle, readOption *ReadOption, onReadSizeFn func(size Size)) (count int, err error) {
	v.dataFileAccessLock.RLock()
	defer v.dataFileAccessLock.RUnlock()

	if v.nm == nil {
		glog.V(0).Infof("volume %d: needle map not loaded; read returns not-found", v.Id)
		return -1, ErrorNotFound
	}

	nv, ok := v.nm.Get(n.Id)
	if !ok || nv.Offset.IsZero() {
		return -1, ErrorNotFound
	}
	readSize := nv.Size
	if readSize.IsDeleted() {
		if readOption != nil && readOption.ReadDeleted && readSize != TombstoneFileSize {
			glog.V(3).Infof("reading deleted %s", n.String())
			readSize = -readSize
		} else {
			return -1, ErrorDeleted
		}
	}
	if readSize == 0 {
		return 0, nil
	}
	if onReadSizeFn != nil {
		onReadSizeFn(readSize)
	}
	if readOption != nil && readOption.AttemptMetaOnly && readSize > PagedReadLimit {
		readOption.VolumeRevision = v.SuperBlock.CompactionRevision
		err = n.ReadNeedleMeta(v.DataBackend, nv.Offset.ToActualOffset(), readSize, v.Version())
		if err == needle.ErrorSizeMismatch && OffsetSize == 4 {
			readOption.IsOutOfRange = true
			err = n.ReadNeedleMeta(v.DataBackend, nv.Offset.ToActualOffset()+int64(MaxPossibleVolumeSize), readSize, v.Version())
		}
		if err != nil {
			return 0, err
		}
		if !n.IsCompressed() && !n.IsChunkedManifest() {
			readOption.IsMetaOnly = true
		}
	}
	if readOption == nil || !readOption.IsMetaOnly {
		err = n.ReadData(v.DataBackend, nv.Offset.ToActualOffset(), readSize, v.Version())
		v.checkReadWriteError(err)
		if err != nil {
			return 0, err
		}
	}
	count = int(n.DataSize)
	if !n.HasTtl() {
		return
	}
	ttlMinutes := n.Ttl.Minutes()
	if ttlMinutes == 0 {
		return
	}
	if !n.HasLastModifiedDate() {
		return
	}
	if time.Now().Before(time.Unix(0, int64(n.AppendAtNs)).Add(time.Duration(ttlMinutes) * time.Minute)) {
		return
	}
	return -1, ErrorNotFound
}

// read needle at a specific offset
func (v *Volume) readNeedleMetaAt(n *needle.Needle, offset int64, size int32) (err error) {
	v.dataFileAccessLock.RLock()
	defer v.dataFileAccessLock.RUnlock()
	// read deleted needle meta data
	if size < 0 {
		size = 0
	}
	err = n.ReadNeedleMeta(v.DataBackend, offset, Size(size), v.Version())
	if err == needle.ErrorSizeMismatch && OffsetSize == 4 {
		err = n.ReadNeedleMeta(v.DataBackend, offset+int64(MaxPossibleVolumeSize), Size(size), v.Version())
	}
	if err != nil {
		return err
	}
	return nil
}

// read fills in Needle content by looking up n.Id from NeedleMapper
func (v *Volume) readNeedleDataInto(n *needle.Needle, readOption *ReadOption, writer io.Writer, offset int64, size int64) (err error) {

	if !readOption.HasSlowRead {
		v.dataFileAccessLock.RLock()
		defer v.dataFileAccessLock.RUnlock()
	}

	if readOption.HasSlowRead {
		v.dataFileAccessLock.RLock()
	}
	if v.nm == nil {
		if readOption.HasSlowRead {
			v.dataFileAccessLock.RUnlock()
		}
		glog.V(0).Infof("volume %d: needle map not loaded; read returns not-found", v.Id)
		return ErrorNotFound
	}
	nv, ok := v.nm.Get(n.Id)
	if readOption.HasSlowRead {
		v.dataFileAccessLock.RUnlock()
	}

	if !ok || nv.Offset.IsZero() {
		return ErrorNotFound
	}
	readSize := nv.Size
	if readSize.IsDeleted() {
		if readOption != nil && readOption.ReadDeleted && readSize != TombstoneFileSize {
			glog.V(3).Infof("reading deleted %s", n.String())
			readSize = -readSize
		} else {
			return ErrorDeleted
		}
	}
	if readSize == 0 {
		return nil
	}

	actualOffset := nv.Offset.ToActualOffset()
	if readOption.IsOutOfRange {
		actualOffset += int64(MaxPossibleVolumeSize)
	}

	buf := mem.Allocate(min(readOption.ReadBufferSize, int(size)))
	defer mem.Free(buf)

	// read needle data
	crc := needle.CRC(0)
	for x := offset; x < offset+size; x += int64(len(buf)) {

		if readOption.HasSlowRead {
			v.dataFileAccessLock.RLock()
		}
		// possibly re-read needle offset if volume is compacted
		if readOption.VolumeRevision != v.SuperBlock.CompactionRevision {
			if v.nm == nil {
				if readOption.HasSlowRead {
					v.dataFileAccessLock.RUnlock()
				}
				glog.V(0).Infof("volume %d: needle map not loaded mid-read", v.Id)
				return ErrorNotFound
			}
			// the volume is compacted
			nv, ok = v.nm.Get(n.Id)
			if !ok || nv.Offset.IsZero() {
				if readOption.HasSlowRead {
					v.dataFileAccessLock.RUnlock()
				}
				return ErrorNotFound
			}
			actualOffset = nv.Offset.ToActualOffset()
			readOption.VolumeRevision = v.SuperBlock.CompactionRevision
		}
		count, err := n.ReadNeedleData(v.DataBackend, actualOffset, buf, x)
		if readOption.HasSlowRead {
			v.dataFileAccessLock.RUnlock()
		}
		// Thread the underlying read error through the EIO tracker.
		// Without this, large/range GETs through readNeedleDataInto
		// would never trip IoErrorTolerance even on a failing disk.
		// io.EOF is treated as a clean end-of-stream below, not an
		// error.
		if err != nil && err != io.EOF {
			v.checkReadWriteError(err)
		}

		toWrite := min(count, int(offset+size-x))
		if toWrite > 0 {
			crc = crc.Update(buf[0:toWrite])
			// Note: CRC validation happens after the loop completes (see below)
			// to avoid performance overhead in the hot read path
			if _, err = writer.Write(buf[0:toWrite]); err != nil {
				return fmt.Errorf("ReadNeedleData write: %w", err)
			}
		}
		if err != nil {
			if err == io.EOF {
				err = nil
				break
			}
			return fmt.Errorf("ReadNeedleData: %w", err)
		}
		if count <= 0 {
			break
		}
	}
	// Whole-needle read completed without a backend error — clear any
	// pending EIO streak. If a non-EIO failure happens later (CRC etc.)
	// we still return that error to the caller, but the disk itself
	// produced clean bytes.
	v.checkReadWriteError(nil)
	if offset == 0 && size == int64(n.DataSize) && (n.Checksum != crc && uint32(n.Checksum) != crc.Value()) {
		// the crc.Value() function is to be deprecated. this double checking is for backward compatibility
		// with seaweed version using crc.Value() instead of uint32(crc), which appears in commit 056c480eb
		// and switch appeared in version 3.09.
		stats.VolumeServerHandlerCounter.WithLabelValues(stats.ErrorCRC).Inc()
		return fmt.Errorf("ReadNeedleData checksum %v expected %v for Needle: %v,%v", crc, n.Checksum, v.Id, n)
	}
	return nil

}

func min(x, y int) int {
	if x < y {
		return x
	}
	return y
}

// read fills in Needle content by looking up n.Id from NeedleMapper
func (v *Volume) ReadNeedleBlob(offset int64, size Size) ([]byte, error) {
	v.dataFileAccessLock.RLock()
	defer v.dataFileAccessLock.RUnlock()

	blob, err := needle.ReadNeedleBlob(v.DataBackend, offset, size, v.Version())
	v.checkReadWriteError(err)
	return blob, err
}

type VolumeFileScanner interface {
	VisitSuperBlock(super_block.SuperBlock) error
	ReadNeedleBody() bool
	VisitNeedle(n *needle.Needle, offset int64, needleHeader, needleBody []byte) error
}

func ScanVolumeFile(dirname string, collection string, id needle.VolumeId,
	needleMapKind NeedleMapKind,
	volumeFileScanner VolumeFileScanner) (err error) {
	var v *Volume
	if v, err = loadVolumeWithoutIndex(dirname, collection, id, needleMapKind, needle.GetCurrentVersion()); err != nil {
		return fmt.Errorf("failed to load volume %d: %w", id, err)
	}
	if err = volumeFileScanner.VisitSuperBlock(v.SuperBlock); err != nil {
		return fmt.Errorf("failed to process volume %d super block: %w", id, err)
	}
	defer v.Close()

	version := v.Version()

	offset := int64(v.SuperBlock.BlockSize())

	return ScanVolumeFileFrom(version, v.DataBackend, offset, volumeFileScanner)
}

func ScanVolumeFileFrom(version needle.Version, datBackend backend.BackendStorageFile, offset int64, volumeFileScanner VolumeFileScanner) (err error) {
	n, nh, rest, e := needle.ReadNeedleHeader(datBackend, version, offset)
	if e != nil {
		if e == io.EOF {
			return nil
		}
		return fmt.Errorf("cannot read %s at offset %d: %w", datBackend.Name(), offset, e)
	}
	for n != nil {
		var needleBody []byte
		if volumeFileScanner.ReadNeedleBody() {
			// println("needle", n.Id.String(), "offset", offset, "size", n.Size, "rest", rest)
			if needleBody, err = n.ReadNeedleBody(datBackend, version, offset+NeedleHeaderSize, rest); err != nil {
				glog.V(0).Infof("cannot read needle head [%d, %d) body [%d, %d) body length %d: %v", offset, offset+NeedleHeaderSize, offset+NeedleHeaderSize, offset+NeedleHeaderSize+rest, rest, err)
				// err = fmt.Errorf("cannot read needle body: %v", err)
				// return
			}
		}
		err := volumeFileScanner.VisitNeedle(n, offset, nh, needleBody)
		if err == io.EOF {
			return nil
		}
		if err != nil {
			glog.V(0).Infof("visit needle error: %v", err)
			return fmt.Errorf("visit needle error: %w", err)
		}
		offset += NeedleHeaderSize + rest
		glog.V(4).Infof("==> new entry offset %d", offset)
		if n, nh, rest, err = needle.ReadNeedleHeader(datBackend, version, offset); err != nil {
			if err == io.EOF {
				return nil
			}
			return fmt.Errorf("cannot read needle header at offset %d: %w", offset, err)
		}
		glog.V(4).Infof("new entry needle size:%d rest:%d", n.Size, rest)
	}
	return nil
}
