// Host baseline for the rawsum64 operator.
//
// Reads a file as a little-endian uint64 stream, zero-pads the final partial
// word, and accumulates with uint64 wraparound semantics.
#include <stdint.h>

#include <cerrno>
#include <cstdio>
#include <cstring>
#include <fcntl.h>
#include <unistd.h>

#include <vector>

int main(int argc, char** argv) {
  if (argc != 2) {
    std::fprintf(stderr, "usage: %s <file>\n", argv[0]);
    return 2;
  }
  int fd = open(argv[1], O_RDONLY);
  if (fd < 0) {
    std::fprintf(stderr, "open %s: %s\n", argv[1], std::strerror(errno));
    return 1;
  }

  constexpr size_t kBufferSize = 8 * 1024 * 1024;
  std::vector<unsigned char> buffer(kBufferSize + 8, 0);
  size_t carry = 0;
  uint64_t sum = 0;
  for (;;) {
    ssize_t n = read(fd, buffer.data() + carry, kBufferSize);
    if (n < 0) {
      std::fprintf(stderr, "read %s: %s\n", argv[1], std::strerror(errno));
      close(fd);
      return 1;
    }
    if (n == 0) break;
    size_t total = carry + static_cast<size_t>(n);
    size_t full = total / 8 * 8;
    for (size_t i = 0; i < full; i += 8) {
      uint64_t word = 0;
      for (size_t j = 0; j < 8; ++j) {
        word |= static_cast<uint64_t>(buffer[i + j]) << (8 * j);
      }
      sum += word;
    }
    carry = total - full;
    if (carry != 0) {
      std::memmove(buffer.data(), buffer.data() + full, carry);
    }
  }
  if (carry != 0) {
    for (size_t i = carry; i < 8; ++i) buffer[i] = 0;
    uint64_t word = 0;
    for (size_t j = 0; j < 8; ++j) {
      word |= static_cast<uint64_t>(buffer[j]) << (8 * j);
    }
    sum += word;
  }
  close(fd);
  std::printf("%llu\n", static_cast<unsigned long long>(sum));
  return 0;
}
