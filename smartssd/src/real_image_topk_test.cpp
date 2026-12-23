// Host-side correctness tests for the real 32x32 RGB SmartSSD operator.
#include "real_image_topk.h"

#include <algorithm>
#include <cstdint>
#include <cstdio>
#include <string>
#include <utility>
#include <vector>

namespace {

int checks = 0;
int failures = 0;

void check(bool condition, const std::string& message) {
  ++checks;
  if (!condition) {
    ++failures;
    std::fprintf(stderr, "FAIL: %s\n", message.c_str());
  }
}

std::string merge_partials(const std::vector<std::string>& partials, int k) {
  std::vector<std::pair<int64_t, int64_t>> hits;
  for (const std::string& partial : partials) {
    std::size_t cursor = 0;
    while (cursor < partial.size()) {
      const std::size_t comma = partial.find(',', cursor);
      const std::string entry =
          partial.substr(cursor, comma == std::string::npos
                                      ? std::string::npos
                                      : comma - cursor);
      const std::size_t colon = entry.find(':');
      hits.emplace_back(std::stoll(entry.substr(0, colon)),
                        std::stoll(entry.substr(colon + 1)));
      if (comma == std::string::npos) {
        break;
      }
      cursor = comma + 1;
    }
  }
  std::sort(hits.begin(), hits.end(),
            [](const auto& left, const auto& right) {
              if (left.second != right.second) {
                return left.second < right.second;
              }
              return left.first < right.first;
            });
  std::string output;
  for (std::size_t i = 0; i < hits.size() && static_cast<int>(i) < k; ++i) {
    if (i != 0) {
      output += ',';
    }
    output += std::to_string(hits[i].first) + ":" +
              std::to_string(hits[i].second);
  }
  return output;
}

}  // namespace

int main() {
  const int records = 33;
  std::vector<uint8_t> gallery(
      static_cast<std::size_t>(records) * csd::kRealImageRecordSize, 0);
  for (int r = 0; r < records; ++r) {
    uint8_t* record =
        gallery.data() + static_cast<std::size_t>(r) *
                             csd::kRealImageRecordSize;
    for (int y = 0; y < csd::kRealImageSide; ++y) {
      for (int x = 0; x < csd::kRealImageSide; ++x) {
        const int pixel = (y * csd::kRealImageSide + x) * 3;
        record[pixel] = static_cast<uint8_t>((x * 5 + r * 3) & 0xFF);
        record[pixel + 1] =
            static_cast<uint8_t>((y * 5 + r * 7) & 0xFF);
        record[pixel + 2] =
            static_cast<uint8_t>(((x + y) * 2 + r) & 0xFF);
      }
    }
    record[csd::kRealImagePixels] = static_cast<uint8_t>(r % 10);
  }

  int32_t query[csd::kRealImageDescriptorDims];
  csd::real_image_descriptor(
      gallery.data() + 11 * csd::kRealImageRecordSize, query);
  check(query[0] > 0, "descriptor must accumulate RGB values");

  const std::string full = csd::real_image_topk(
      gallery.data(), 0, static_cast<int64_t>(gallery.size()),
      csd::kRealImageRecordSize, query, 5);
  check(full.rfind("11:0", 0) == 0,
        "the exact-record query must rank first: " + full);

  std::vector<std::string> partials;
  const int chunks = 7;
  for (int c = 0; c < chunks; ++c) {
    const int64_t first = static_cast<int64_t>(records) * c / chunks;
    const int64_t last = static_cast<int64_t>(records) * (c + 1) / chunks;
    const int64_t base = first * csd::kRealImageRecordSize;
    const int64_t size = (last - first) * csd::kRealImageRecordSize;
    partials.push_back(csd::real_image_topk(
        gallery.data() + base, base, size, csd::kRealImageRecordSize,
        query, 5));
  }
  check(merge_partials(partials, 5) == full,
        "per-chunk real-image top-k merge must equal whole-gallery scan");

  const int expanded_k = csd::kRealImageTopKMax;
  check(expanded_k >= 20, "real-image Top-K must support k=20");
  const std::string expanded = csd::real_image_topk(
      gallery.data(), 0, static_cast<int64_t>(gallery.size()),
      csd::kRealImageRecordSize, query, expanded_k);
  check(std::count(expanded.begin(), expanded.end(), ',') + 1 == expanded_k,
        "k=20 result must contain 20 hits");
  std::vector<std::string> expanded_partials;
  for (int c = 0; c < chunks; ++c) {
    const int64_t first = static_cast<int64_t>(records) * c / chunks;
    const int64_t last = static_cast<int64_t>(records) * (c + 1) / chunks;
    const int64_t base = first * csd::kRealImageRecordSize;
    const int64_t size = (last - first) * csd::kRealImageRecordSize;
    expanded_partials.push_back(csd::real_image_topk(
        gallery.data() + base, base, size, csd::kRealImageRecordSize,
        query, expanded_k));
  }
  check(merge_partials(expanded_partials, expanded_k) == expanded,
        "per-chunk k=20 merge must equal whole-gallery scan");

  const std::string zero_query(
      ((csd::kRealImageDescriptorDims * 4 + 2) / 3) * 4, 'A');
  int32_t decoded[csd::kRealImageDescriptorDims];
  csd::decode_real_image_query(zero_query, decoded);
  for (int i = 0; i < csd::kRealImageDescriptorDims; ++i) {
    check(decoded[i] == 0, "zero base64 query must decode to zero features");
  }

  if (failures == 0) {
    std::printf("real_image_topk_test: all %d checks passed\n", checks);
    return 0;
  }
  std::fprintf(stderr, "real_image_topk_test: %d of %d checks failed\n",
               failures, checks);
  return 1;
}
