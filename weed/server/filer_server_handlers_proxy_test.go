package weed_server

import (
	"context"
	"sync"
	"sync/atomic"
	"testing"
	"time"
)

func TestProxySemaphore_LimitsConcurrency(t *testing.T) {
	host := "test-volume:8080"
	defer proxySemaphores.Delete(host)

	var running atomic.Int32
	var maxSeen atomic.Int32
	var wg sync.WaitGroup

	// Launch more goroutines than the semaphore allows
	total := proxyReadConcurrencyPerVolumeServer * 3
	for i := 0; i < total; i++ {
		wg.Add(1)
		go func() {
			defer wg.Done()
			if err := acquireProxySemaphore(context.Background(), host); err != nil {
				t.Errorf("acquire: %v", err)
				return
			}
			defer releaseProxySemaphore(host)

			cur := running.Add(1)
			// Track peak concurrency
			for {
				old := maxSeen.Load()
				if cur <= old || maxSeen.CompareAndSwap(old, cur) {
					break
				}
			}
			time.Sleep(time.Millisecond)
			running.Add(-1)
		}()
	}
	wg.Wait()

	peak := maxSeen.Load()
	if peak > int32(proxyReadConcurrencyPerVolumeServer) {
		t.Fatalf("peak concurrency %d exceeded limit %d", peak, proxyReadConcurrencyPerVolumeServer)
	}
	if peak == 0 {
		t.Fatal("no goroutines ran")
	}
}

func TestProxySemaphore_ContextCancellation(t *testing.T) {
	host := "test-cancel:8080"
	defer proxySemaphores.Delete(host)

	// Fill the semaphore
	for i := 0; i < proxyReadConcurrencyPerVolumeServer; i++ {
		if err := acquireProxySemaphore(context.Background(), host); err != nil {
			t.Fatalf("fill acquire: %v", err)
		}
	}

	// Try to acquire with a cancelled context
	ctx, cancel := context.WithCancel(context.Background())
	cancel()
	err := acquireProxySemaphore(ctx, host)
	if err == nil {
		t.Fatal("expected error from cancelled context")
	}

	// Clean up
	for i := 0; i < proxyReadConcurrencyPerVolumeServer; i++ {
		releaseProxySemaphore(host)
	}
}

func TestProxySemaphore_PerHostIsolation(t *testing.T) {
	hostA := "volume-a:8080"
	hostB := "volume-b:8080"
	defer proxySemaphores.Delete(hostA)
	defer proxySemaphores.Delete(hostB)

	// Fill hostA's semaphore
	for i := 0; i < proxyReadConcurrencyPerVolumeServer; i++ {
		if err := acquireProxySemaphore(context.Background(), hostA); err != nil {
			t.Fatalf("fill hostA: %v", err)
		}
	}

	// hostB should still be acquirable
	if err := acquireProxySemaphore(context.Background(), hostB); err != nil {
		t.Fatalf("hostB should not be blocked by hostA: %v", err)
	}
	releaseProxySemaphore(hostB)

	// Clean up hostA
	for i := 0; i < proxyReadConcurrencyPerVolumeServer; i++ {
		releaseProxySemaphore(hostA)
	}
}

func TestSummarizeComputeTimingCompositeCSDPaths(t *testing.T) {
	summary := summarizeComputeTiming([]chunkComputeTiming{
		{
			Direct:       false,
			Path:         "cache+fpga-real-image-topk",
			DeviceReadMs: 10,
			KernelMs:     20,
			PayloadBytes: 4096,
		},
		{
			Direct:       true,
			Path:         "direct+fpga-real-image-topk",
			DeviceReadMs: 30,
			KernelMs:     40,
			PayloadBytes: 4096,
		},
	})
	if summary.Chunks != 2 || summary.DirectHits != 1 || summary.CacheHits != 1 {
		t.Fatalf("unexpected timing summary: %+v", summary)
	}
	if summary.DeviceReadMs != 40 || summary.KernelMs != 60 || summary.PayloadBytes != 8192 {
		t.Fatalf("unexpected aggregated stages: %+v", summary)
	}
}

func TestParseComputeFanout(t *testing.T) {
	tests := []struct {
		name    string
		raw     string
		want    int
		wantErr bool
	}{
		{name: "default", raw: "", want: computeChunkFanoutConcurrency},
		{name: "minimum", raw: "1", want: 1},
		{name: "experiment grid", raw: "4", want: 4},
		{name: "maximum", raw: "32", want: computeChunkMaxFanout},
		{name: "zero", raw: "0", wantErr: true},
		{name: "negative", raw: "-1", wantErr: true},
		{name: "too large", raw: "33", wantErr: true},
		{name: "not a number", raw: "many", wantErr: true},
	}
	for _, test := range tests {
		t.Run(test.name, func(t *testing.T) {
			got, err := parseComputeFanout(test.raw)
			if (err != nil) != test.wantErr {
				t.Fatalf("parseComputeFanout(%q) error = %v, wantErr %t", test.raw, err, test.wantErr)
			}
			if !test.wantErr && got != test.want {
				t.Fatalf("parseComputeFanout(%q) = %d, want %d", test.raw, got, test.want)
			}
		})
	}
}

func TestEffectiveComputeFanout(t *testing.T) {
	tests := []struct {
		requested int
		chunks    int
		want      int
	}{
		{requested: 8, chunks: 1, want: 1},
		{requested: 4, chunks: 16, want: 4},
		{requested: 8, chunks: 4, want: 4},
		{requested: 1, chunks: 32, want: 1},
		{requested: 8, chunks: 0, want: 0},
	}
	for _, test := range tests {
		if got := effectiveComputeFanout(test.requested, test.chunks); got != test.want {
			t.Fatalf("effectiveComputeFanout(%d, %d) = %d, want %d", test.requested, test.chunks, got, test.want)
		}
	}
}

func TestSummarizeComputeTimingScheduleDiagnostics(t *testing.T) {
	summary := summarizeComputeTiming([]chunkComputeTiming{
		{Host: "192.168.0.11:8080", Attempts: 1},
		{Host: "192.168.0.10:8080", Attempts: 2, FailedHosts: []string{"192.168.0.11:8080"}},
	})
	if summary.HostHits["192.168.0.11:8080"] != 1 || summary.HostHits["192.168.0.10:8080"] != 1 {
		t.Fatalf("unexpected host hits: %+v", summary.HostHits)
	}
	if summary.FailedHosts["192.168.0.11:8080"] != 1 {
		t.Fatalf("unexpected failed host counts: %+v", summary.FailedHosts)
	}
	if summary.Retries != 1 || summary.RetrySuccess != 1 {
		t.Fatalf("unexpected retry summary: %+v", summary)
	}
}
