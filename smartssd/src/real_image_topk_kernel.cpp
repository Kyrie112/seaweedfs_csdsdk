// FPGA kernel for the CIFAR-10 real-image top-k operator.
//
// The kernel scans 4096-byte records in device global memory. Each record is:
//   3072 RGB bytes | 1 label byte | 1023 padding bytes
//
// It computes the same 144-feature integer descriptor as real_image_topk.h:
//   - 48 spatial RGB cell means
//   - 32 horizontal/vertical edge strengths
//   - 64 RGB histogram bins
// and keeps the best k hits in on-chip arrays.

#include <stdint.h>

#define IMAGE_SIDE 32
#define IMAGE_CHANNELS 3
#define IMAGE_PIXEL_BYTES (IMAGE_SIDE * IMAGE_SIDE * IMAGE_CHANNELS)
#define GRID_SIDE 4
#define CELL_SIDE (IMAGE_SIDE / GRID_SIDE)
#define COLOR_DIMS (GRID_SIDE * GRID_SIDE * IMAGE_CHANNELS)
#define EDGE_DIMS (GRID_SIDE * GRID_SIDE * 2)
#define HIST_SIDE 4
#define HIST_DIMS (HIST_SIDE * HIST_SIDE * HIST_SIDE)
#define DESCRIPTOR_DIMS (COLOR_DIMS + EDGE_DIMS + HIST_DIMS)
#define RECORD_BYTES 4096
#define MAX_K 20

extern "C" {
void real_image_topk(const unsigned char* records, uint32_t payload_shift,
                     uint32_t record_count, uint64_t base_index,
                     const int32_t* query_descriptor, uint32_t k,
                     uint64_t* out_index, uint64_t* out_distance) {
#pragma HLS INTERFACE m_axi port=records offset=slave bundle=gmem0
#pragma HLS INTERFACE m_axi port=query_descriptor offset=slave bundle=gmem1
#pragma HLS INTERFACE m_axi port=out_index offset=slave bundle=gmem1
#pragma HLS INTERFACE m_axi port=out_distance offset=slave bundle=gmem1
#pragma HLS INTERFACE s_axilite port=records bundle=control
#pragma HLS INTERFACE s_axilite port=payload_shift bundle=control
#pragma HLS INTERFACE s_axilite port=record_count bundle=control
#pragma HLS INTERFACE s_axilite port=base_index bundle=control
#pragma HLS INTERFACE s_axilite port=query_descriptor bundle=control
#pragma HLS INTERFACE s_axilite port=k bundle=control
#pragma HLS INTERFACE s_axilite port=out_index bundle=control
#pragma HLS INTERFACE s_axilite port=out_distance bundle=control
#pragma HLS INTERFACE s_axilite port=return bundle=control

  if (k == 0) {
    return;
  }
  if (k > MAX_K) {
    k = MAX_K;
  }
  const uint32_t limit = record_count < k ? record_count : k;
  if (limit == 0) {
    return;
  }

  int32_t query[DESCRIPTOR_DIMS];
#pragma HLS ARRAY_PARTITION variable=query complete dim=1
copy_query:
  for (int i = 0; i < DESCRIPTOR_DIMS; ++i) {
#pragma HLS UNROLL
    query[i] = query_descriptor[i];
  }

  uint64_t best_index[MAX_K];
  int64_t best_distance[MAX_K];
#pragma HLS ARRAY_PARTITION variable=best_index complete dim=1
#pragma HLS ARRAY_PARTITION variable=best_distance complete dim=1
init_best:
  for (int i = 0; i < MAX_K; ++i) {
#pragma HLS UNROLL
    best_index[i] = 0;
    best_distance[i] = 0x7FFFFFFFFFFFFFFFLL;
  }

record_loop:
  for (uint32_t r = 0; r < record_count; ++r) {
    const uint32_t record_offset =
        payload_shift + r * (uint32_t)RECORD_BYTES;
    int32_t color[COLOR_DIMS];
    int32_t edge[EDGE_DIMS];
    int32_t histogram[HIST_DIMS];
    uint8_t luma[IMAGE_SIDE * IMAGE_SIDE];
#pragma HLS ARRAY_PARTITION variable=color complete dim=1
#pragma HLS ARRAY_PARTITION variable=edge complete dim=1
#pragma HLS ARRAY_PARTITION variable=histogram complete dim=1
#pragma HLS ARRAY_PARTITION variable=luma cyclic factor=4 dim=1

  init_descriptor:
    for (int i = 0; i < COLOR_DIMS; ++i) {
#pragma HLS UNROLL
      color[i] = 0;
    }
    for (int i = 0; i < EDGE_DIMS; ++i) {
#pragma HLS UNROLL
      edge[i] = 0;
    }
    for (int i = 0; i < HIST_DIMS; ++i) {
#pragma HLS UNROLL
      histogram[i] = 0;
    }

  pixel_loop:
    for (int y = 0; y < IMAGE_SIDE; ++y) {
    pixel_inner:
      for (int x = 0; x < IMAGE_SIDE; ++x) {
#pragma HLS PIPELINE II=1
        const int pixel =
            record_offset + (y * IMAGE_SIDE + x) * IMAGE_CHANNELS;
        const int r8 = records[pixel];
        const int g8 = records[pixel + 1];
        const int b8 = records[pixel + 2];
        const int cell = (y / CELL_SIDE) * GRID_SIDE + x / CELL_SIDE;
        color[cell * IMAGE_CHANNELS] += r8;
        color[cell * IMAGE_CHANNELS + 1] += g8;
        color[cell * IMAGE_CHANNELS + 2] += b8;
        luma[y * IMAGE_SIDE + x] =
            (uint8_t)((77 * r8 + 150 * g8 + 29 * b8) >> 8);
        const int bin = ((r8 >> 6) << 4) | ((g8 >> 6) << 2) | (b8 >> 6);
        histogram[bin] += 1;
      }
    }

  edge_loop:
    for (int y = 0; y + 1 < IMAGE_SIDE; ++y) {
    edge_inner:
      for (int x = 0; x + 1 < IMAGE_SIDE; ++x) {
#pragma HLS PIPELINE II=1
        const int cell = (y / CELL_SIDE) * GRID_SIDE + x / CELL_SIDE;
        const int value = luma[y * IMAGE_SIDE + x];
        const int dx = value - luma[y * IMAGE_SIDE + x + 1];
        const int dy = value - luma[(y + 1) * IMAGE_SIDE + x];
        edge[cell * 2] += dx < 0 ? -dx : dx;
        edge[cell * 2 + 1] += dy < 0 ? -dy : dy;
      }
    }

    int64_t distance = 0;

  color_distance:
    for (int i = 0; i < COLOR_DIMS; ++i) {
#pragma HLS UNROLL
      const int value = color[i] / (CELL_SIDE * CELL_SIDE);
      const int64_t delta = (int64_t)value - (int64_t)query[i];
      distance += delta < 0 ? -delta : delta;
    }
  edge_distance:
    for (int i = 0; i < EDGE_DIMS; ++i) {
#pragma HLS UNROLL
      const int value = edge[i] / (CELL_SIDE * CELL_SIDE);
      const int64_t delta =
          (int64_t)value - (int64_t)query[COLOR_DIMS + i];
      distance += delta < 0 ? -delta : delta;
    }
  hist_distance:
    for (int i = 0; i < HIST_DIMS; ++i) {
#pragma HLS UNROLL
      const int value = histogram[i] * 4;
      const int64_t delta =
          (int64_t)value - (int64_t)query[COLOR_DIMS + EDGE_DIMS + i];
      distance += delta < 0 ? -delta : delta;
    }

    const uint64_t index = base_index + r;
    if (distance < best_distance[limit - 1] ||
        (distance == best_distance[limit - 1] &&
         index < best_index[limit - 1])) {
      int slot = (int)limit - 1;
    insert_loop:
      for (int i = (int)limit - 1; i > 0; --i) {
#pragma HLS UNROLL
        if (best_distance[i - 1] > distance ||
            (best_distance[i - 1] == distance &&
             best_index[i - 1] > index)) {
          best_distance[i] = best_distance[i - 1];
          best_index[i] = best_index[i - 1];
          slot = i - 1;
        }
      }
      best_distance[slot] = distance;
      best_index[slot] = index;
    }
  }

write_out:
  for (uint32_t i = 0; i < limit; ++i) {
#pragma HLS UNROLL
    out_index[i] = best_index[i];
    out_distance[i] = (uint64_t)best_distance[i];
  }
}
}
