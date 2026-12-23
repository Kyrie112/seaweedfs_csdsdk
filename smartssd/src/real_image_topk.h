// Near-storage top-k search for real 32x32 RGB images stored in a record file.
//
// Record layout (4096 bytes):
//   [0, 3072)  RGB pixels, row-major, three interleaved channels
//   [3072]     CIFAR-10 class label (ignored by the operator)
//   [3073,4096) zero padding, keeping every record 512-byte aligned
//
// Descriptor: a 4x4 spatial grid. Each cell accumulates the R, G and B values
// of its 8x8 pixels, producing 16 * 3 = 48 integer features. The streaming
// implementation preserves coarse color and spatial structure without a
// floating-point model.
#ifndef CSD_REAL_IMAGE_TOPK_H
#define CSD_REAL_IMAGE_TOPK_H

#include "image_topk.h"

#include <cstddef>
#include <cstdint>
#include <stdexcept>
#include <string>
#include <vector>

namespace csd {

constexpr int kRealImageSide = 32;
constexpr int kRealImageChannels = 3;
constexpr int kRealImagePixels = kRealImageSide * kRealImageSide *
                                kRealImageChannels;
constexpr int kRealImageGridSide = 4;
constexpr int kRealImageCellSide =
    kRealImageSide / kRealImageGridSide;
constexpr int kRealImageColorDims =
    kRealImageGridSide * kRealImageGridSide * kRealImageChannels;
constexpr int kRealImageEdgeDims =
    kRealImageGridSide * kRealImageGridSide * 2;
constexpr int kRealImageHistSide = 4;
constexpr int kRealImageHistDims =
    kRealImageHistSide * kRealImageHistSide * kRealImageHistSide;
constexpr int kRealImageDescriptorDims =
    kRealImageColorDims + kRealImageEdgeDims + kRealImageHistDims;
constexpr int kRealImageRecordSize = 4096;
constexpr int kRealImageTopKMax = 20;

inline void real_image_descriptor(const uint8_t* record, int32_t* out) {
  int32_t color[kRealImageColorDims] = {};
  int32_t edge[kRealImageEdgeDims] = {};
  int32_t histogram[kRealImageHistDims] = {};
  uint8_t luma[kRealImageSide * kRealImageSide];

  for (int y = 0; y < kRealImageSide; ++y) {
    const int cell_y = y / kRealImageCellSide;
    for (int x = 0; x < kRealImageSide; ++x) {
      const int cell_x = x / kRealImageCellSide;
      const int cell = cell_y * kRealImageGridSide + cell_x;
      const uint8_t* pixel =
          record + (y * kRealImageSide + x) * kRealImageChannels;
      const int r = pixel[0], g = pixel[1], b = pixel[2];
      color[cell * kRealImageChannels] += r;
      color[cell * kRealImageChannels + 1] += g;
      color[cell * kRealImageChannels + 2] += b;
      luma[y * kRealImageSide + x] =
          static_cast<uint8_t>((77 * r + 150 * g + 29 * b) >> 8);
      const int shift = 8 - 2;
      const int bin = ((r >> shift) << 4) | ((g >> shift) << 2) |
                      (b >> shift);
      ++histogram[bin];
    }
  }

  const int pixels_per_cell = kRealImageCellSide * kRealImageCellSide;
  for (int i = 0; i < kRealImageColorDims; ++i) {
    out[i] = color[i] / pixels_per_cell;
  }
  for (int y = 0; y + 1 < kRealImageSide; ++y) {
    for (int x = 0; x + 1 < kRealImageSide; ++x) {
      const int cell = (y / kRealImageCellSide) * kRealImageGridSide +
                       x / kRealImageCellSide;
      const int value = luma[y * kRealImageSide + x];
      edge[cell * 2] += std::abs(value - luma[y * kRealImageSide + x + 1]);
      edge[cell * 2 + 1] +=
          std::abs(value - luma[(y + 1) * kRealImageSide + x]);
    }
  }
  for (int i = 0; i < kRealImageEdgeDims; ++i) {
    out[kRealImageColorDims + i] = edge[i] / pixels_per_cell;
  }
  for (int i = 0; i < kRealImageHistDims; ++i) {
    out[kRealImageColorDims + kRealImageEdgeDims + i] = histogram[i] * 4;
  }
}

inline int64_t real_image_distance(const int32_t* a, const int32_t* b) {
  int64_t distance = 0;
  for (int i = 0; i < kRealImageDescriptorDims; ++i) {
    int64_t delta = static_cast<int64_t>(a[i]) - static_cast<int64_t>(b[i]);
    if (delta < 0) {
      delta = -delta;
    }
    distance += delta;
  }
  return distance;
}

inline void decode_real_image_query(const std::string& encoded, int32_t* out) {
  const std::vector<uint8_t> raw = decode_base64(encoded);
  if (raw.size() !=
      static_cast<std::size_t>(kRealImageDescriptorDims) * 4) {
    throw std::runtime_error(
        "real-image query descriptor has " + std::to_string(raw.size()) +
        " bytes, want " + std::to_string(kRealImageDescriptorDims * 4));
  }
  for (int i = 0; i < kRealImageDescriptorDims; ++i) {
    const uint32_t value = static_cast<uint32_t>(raw[4 * i]) |
                           (static_cast<uint32_t>(raw[4 * i + 1]) << 8) |
                           (static_cast<uint32_t>(raw[4 * i + 2]) << 16) |
                           (static_cast<uint32_t>(raw[4 * i + 3]) << 24);
    out[i] = static_cast<int32_t>(value);
  }
}

inline std::string real_image_topk(const uint8_t* payload, int64_t base,
                                   int64_t size, int64_t record_size,
                                   const int32_t* query, int k) {
  if (record_size < kRealImagePixels || k <= 0) {
    throw std::runtime_error("invalid real-image record size or k");
  }
  std::vector<TopKHit> best;
  best.reserve(static_cast<std::size_t>(k));

  const int64_t end = base + size;
  int64_t offset = ((base + record_size - 1) / record_size) * record_size;
  for (; offset + record_size <= end; offset += record_size) {
    const int64_t local = offset - base;
    int32_t descriptor[kRealImageDescriptorDims];
    real_image_descriptor(payload + local, descriptor);
    const TopKHit hit{offset / record_size,
                      real_image_distance(query, descriptor)};

    if (static_cast<int>(best.size()) == k &&
        (hit.distance > best.back().distance ||
         (hit.distance == best.back().distance && hit.index > best.back().index))) {
      continue;
    }
    std::size_t position = best.size();
    while (position > 0 &&
           (best[position - 1].distance > hit.distance ||
            (best[position - 1].distance == hit.distance &&
             best[position - 1].index > hit.index))) {
      --position;
    }
    best.insert(best.begin() + static_cast<std::ptrdiff_t>(position), hit);
    if (static_cast<int>(best.size()) > k) {
      best.pop_back();
    }
  }

  std::string out;
  for (std::size_t i = 0; i < best.size(); ++i) {
    if (i > 0) {
      out += ',';
    }
    out += std::to_string(best[i].index) + ":" +
           std::to_string(best[i].distance);
  }
  return out;
}

}  // namespace csd

#endif  // CSD_REAL_IMAGE_TOPK_H
