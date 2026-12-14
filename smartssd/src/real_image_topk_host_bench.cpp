// Host-memory benchmark for the real-image descriptor and top-k reference.
//
// This measures the same integer algorithm after the gallery has already been
// downloaded into ordinary host memory. It provides a stronger CPU baseline
// than a Python reference implementation.
#include "real_image_topk.h"

#include <algorithm>
#include <chrono>
#include <cstdint>
#include <fstream>
#include <iostream>
#include <string>
#include <vector>

int main(int argc, char** argv) {
  if (argc != 5 && argc != 6) {
    std::cerr << "usage: " << argv[0]
              << " <gallery.bin> <query.int32.bin> <k> <reps>"
              << " [base_record_offset]\n";
    return 2;
  }
  std::ifstream gallery_file(argv[1], std::ios::binary);
  if (!gallery_file) {
    std::cerr << "cannot open gallery: " << argv[1] << "\n";
    return 1;
  }
  std::vector<uint8_t> gallery(
      (std::istreambuf_iterator<char>(gallery_file)),
      std::istreambuf_iterator<char>());

  std::ifstream query_file(argv[2], std::ios::binary);
  if (!query_file) {
    std::cerr << "cannot open query descriptor: " << argv[2] << "\n";
    return 1;
  }
  int32_t query[csd::kRealImageDescriptorDims];
  query_file.read(reinterpret_cast<char*>(query), sizeof(query));
  if (query_file.gcount() != static_cast<std::streamsize>(sizeof(query))) {
    std::cerr << "short query descriptor\n";
    return 1;
  }

  const int k = std::stoi(argv[3]);
  const int reps = std::max(1, std::stoi(argv[4]));
  int64_t base = 0;
  if (argc == 6) {
    base = std::stoll(argv[5]);
  }
  std::vector<int64_t> timings_ms;
  std::string result;
  for (int rep = 0; rep < reps; ++rep) {
    const auto start = std::chrono::steady_clock::now();
    result = csd::real_image_topk(
        gallery.data(), base, static_cast<int64_t>(gallery.size()),
        csd::kRealImageRecordSize, query, k);
    const auto elapsed = std::chrono::duration_cast<std::chrono::milliseconds>(
        std::chrono::steady_clock::now() - start);
    timings_ms.push_back(elapsed.count());
  }
  std::sort(timings_ms.begin(), timings_ms.end());
  std::cout << "result=" << result << "\n";
  std::cout << "median_ms=" << timings_ms[timings_ms.size() / 2] << "\n";
  return 0;
}
