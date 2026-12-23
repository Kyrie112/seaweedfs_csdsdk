// csd_agent - persistent SmartSSD compute engine used by SeaweedFS volume.
//
// SeaweedFS sends the exact payload range inside a volume .dat file. This
// agent opens the range, streams it into the FPGA sum kernel (file_sum64) and
// returns only the decimal result. No temporary file is created and no whole
// needle is loaded into the SeaweedFS process.

#define CL_HPP_CL_1_2_DEFAULT_BUILD
#define CL_HPP_TARGET_OPENCL_VERSION 120
#define CL_HPP_MINIMUM_OPENCL_VERSION 120
#define CL_HPP_ENABLE_PROGRAM_CONSTRUCTION_FROM_ARRAY_COMPATIBILITY 1
#define CL_USE_DEPRECATED_OPENCL_1_2_APIS

#include <CL/cl2.hpp>
#include <CL/cl_ext_xilinx.h>

#include "aligned_range.h"
#include "image_topk.h"
#include "real_image_topk.h"

#include <arpa/inet.h>
#include <fcntl.h>
#include <netdb.h>
#include <sys/socket.h>
#include <sys/stat.h>
#include <sys/mman.h>
#include <sys/syscall.h>
#include <sys/types.h>
#include <sys/uio.h>
#include <unistd.h>

#include <algorithm>
#include <cerrno>
#include <chrono>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <fstream>
#include <iostream>
#include <map>
#include <memory>
#include <sstream>
#include <string>
#include <vector>

namespace {

#define OCL_CHECK(error, call)                                        \
  call;                                                               \
  if (error != CL_SUCCESS) {                                          \
    throw std::runtime_error(std::string("OpenCL error calling ") + #call); \
  }

// file_sum64 argument counts.
//   v1: (buffer, byte_count, sum_out)
//   v2: (buffer, byte_count, payload_shift, payload_size, sum_out)
// The v2 extra arguments let the device skip the leading bytes of a block
// aligned read window instead of the host shifting the payload, which would
// cost one extra full copy through the P2P mapping.
constexpr int kKernelArgsV1 = 3;
constexpr int kKernelArgsV2 = 5;

// Which read path the agent uses for the payload window.
enum class CachePolicy {
  Direct,    // always O_DIRECT
  Buffered,  // always page-cache reads
  Auto,      // probe the page cache, use it on a hit, else O_DIRECT
};

// Where the input payload is staged before the FPGA kernel consumes it.
enum class MemoryPath {
  P2P,      // read directly into an XCL_MEM_EXT_P2P_BUFFER mapping
  XrtHost,  // read into a host buffer and migrate with XRT/OpenCL
};

const char* memory_path_name(MemoryPath path) {
  return path == MemoryPath::P2P ? "p2p" : "xrt-host";
}

const char* cache_policy_name(CachePolicy policy) {
  switch (policy) {
    case CachePolicy::Direct:
      return "direct";
    case CachePolicy::Buffered:
      return "buffered";
    case CachePolicy::Auto:
      return "auto";
  }
  return "unknown";
}

int64_t elapsed_ms(const std::chrono::steady_clock::time_point& start) {
  return std::chrono::duration_cast<std::chrono::milliseconds>(
             std::chrono::steady_clock::now() - start)
      .count();
}

int64_t elapsed_us(const std::chrono::steady_clock::time_point& start) {
  return std::chrono::duration_cast<std::chrono::microseconds>(
             std::chrono::steady_clock::now() - start)
      .count();
}

// StaleRangeError means the physical range no longer belongs to the object the
// filer planned to compute over (moved by compaction, or reused after a delete).
// It must never be answered with a computed value.
struct StaleRangeError : std::runtime_error {
  explicit StaleRangeError(const std::string& what) : std::runtime_error(what) {}
};

// Counters that make the aligned path auditable from the agent log. The
// direct_hits/direct_misses pair is the evidence that O_DIRECT is actually
// being used for real SeaweedFS needle payloads.
struct AgentStats {
  uint64_t direct_hits = 0;
  uint64_t direct_misses = 0;
  uint64_t short_reads = 0;
  uint64_t legacy_paths = 0;
  uint64_t window_mismatches = 0;
  // Adaptive-path counters: hits are requests served from the page cache,
  // misses/partials are the ones that fell back to O_DIRECT.
  uint64_t stale_ranges = 0;
  uint64_t header_checks = 0;
  uint64_t cache_hits = 0;
  uint64_t cache_partial = 0;
  uint64_t cache_misses = 0;
  uint64_t probe_errors = 0;
};

struct ComputeOutcome {
  std::string result;
  int64_t read_offset = 0;
  int64_t read_size = 0;
  int64_t payload_shift = 0;
  int64_t read_bytes = 0;
  int64_t read_us = 0;
  int64_t read_ms = 0;
  int64_t probe_ms = 0;
  int64_t probe_us = 0;
  int64_t h2d_us = 0;
  int64_t h2d_ms = 0;
  int64_t kernel_us = 0;
  int64_t kernel_ms = 0;
  int64_t total_us = 0;
  bool direct = false;
  bool cache_hit = false;
  bool aligned_kernel = false;
  std::string path;
  std::string memory_path;
  std::string snapshot;
};

struct CacheResidency {
  int64_t offset = 0;
  int64_t size = 0;
  int64_t page_size = 0;
  int64_t resident_pages = 0;
  int64_t total_pages = 0;
  bool resident = false;
};

struct CacheControlOutcome {
  std::string action;
  int64_t elapsed_us = 0;
  CacheResidency before;
  CacheResidency after;
};

int64_t system_page_size() {
  const long value = ::sysconf(_SC_PAGESIZE);
  if (value <= 0) {
    throw std::runtime_error("cannot determine system page size");
  }
  return static_cast<int64_t>(value);
}

CacheResidency inspect_cache_residency(const std::string& path, int64_t offset,
                                       int64_t size) {
  if (offset < 0 || size < 0) {
    throw std::runtime_error("cache residency range must be non-negative");
  }
  CacheResidency result;
  result.offset = offset;
  result.size = size;
  result.page_size = system_page_size();
  if (size == 0) {
    result.resident = true;
    return result;
  }

  const int fd = ::open(path.c_str(), O_RDONLY);
  if (fd < 0) {
    throw std::runtime_error("cannot open cache-control target " + path);
  }
  struct stat file_stat {};
  if (::fstat(fd, &file_stat) != 0) {
    const int saved_errno = errno;
    ::close(fd);
    throw std::runtime_error("cannot stat cache-control target " + path +
                             ": " + std::strerror(saved_errno));
  }
  const int64_t file_size = static_cast<int64_t>(file_stat.st_size);
  const int64_t range_end = std::min(file_size, offset + size);
  if (range_end <= offset) {
    ::close(fd);
    throw std::runtime_error("cache-control range is outside " + path);
  }

  const int64_t map_offset = offset - (offset % result.page_size);
  const int64_t requested_end = offset + size;
  const int64_t clamp_end = std::min(file_size, requested_end);
  const int64_t map_end =
      ((clamp_end + result.page_size - 1) / result.page_size) *
      result.page_size;
  const std::size_t map_length =
      static_cast<std::size_t>(map_end - map_offset);
  void* mapping =
      ::mmap(nullptr, map_length, PROT_READ, MAP_SHARED, fd, map_offset);
  if (mapping == MAP_FAILED) {
    const int saved_errno = errno;
    ::close(fd);
    throw std::runtime_error("cannot map cache-control target " + path +
                             ": " + std::strerror(saved_errno));
  }

  result.total_pages =
      (map_length + static_cast<std::size_t>(result.page_size) - 1) /
      static_cast<std::size_t>(result.page_size);
  std::vector<unsigned char> residency(
      static_cast<std::size_t>(result.total_pages), 0);
  if (::mincore(mapping, map_length, residency.data()) != 0) {
    const int saved_errno = errno;
    ::munmap(mapping, map_length);
    ::close(fd);
    throw std::runtime_error("mincore failed for " + path + ": " +
                             std::strerror(saved_errno));
  }
  for (unsigned char status : residency) {
    if ((status & 1U) != 0U) {
      ++result.resident_pages;
    }
  }
  result.resident = result.resident_pages == result.total_pages;
  ::munmap(mapping, map_length);
  ::close(fd);
  return result;
}

void warm_file_cache(const std::string& path, int64_t offset, int64_t size) {
  if (size <= 0) return;
  const int fd = ::open(path.c_str(), O_RDONLY);
  if (fd < 0) {
    throw std::runtime_error("cannot open warm target " + path);
  }
  struct stat file_stat {};
  if (::fstat(fd, &file_stat) != 0) {
    const int saved_errno = errno;
    ::close(fd);
    throw std::runtime_error("cannot stat warm target " + path + ": " +
                             std::strerror(saved_errno));
  }
  const int64_t available =
      std::min<int64_t>(size, static_cast<int64_t>(file_stat.st_size) - offset);
  if (available <= 0) {
    ::close(fd);
    throw std::runtime_error("warm range is outside " + path);
  }

  (void)::posix_fadvise(fd, offset, available, POSIX_FADV_WILLNEED);
  constexpr int64_t kChunk = 1024 * 1024;
  std::vector<unsigned char> sink(
      static_cast<std::size_t>(std::min<int64_t>(kChunk, available)));
  int64_t done = 0;
  while (done < available) {
    const std::size_t chunk = static_cast<std::size_t>(
        std::min<int64_t>(static_cast<int64_t>(sink.size()), available - done));
    const ssize_t got =
        csd::read_fully_at(fd, sink.data(), chunk, offset + done);
    if (got != static_cast<ssize_t>(chunk)) {
      ::close(fd);
      throw std::runtime_error("short read while warming " + path);
    }
    done += chunk;
  }
  ::close(fd);
}

void evict_file_cache(const std::string& path, int64_t offset, int64_t size) {
  if (size <= 0) return;
  int fd = ::open(path.c_str(), O_RDWR);
  if (fd >= 0) {
    // POSIX_FADV_DONTNEED does not discard dirty pages. Flushing this file
    // first makes the following eviction deterministic after dataset setup.
    (void)::fsync(fd);
  } else {
    fd = ::open(path.c_str(), O_RDONLY);
  }
  if (fd < 0) {
    throw std::runtime_error("cannot open eviction target " + path);
  }
  struct stat file_stat {};
  if (::fstat(fd, &file_stat) != 0) {
    const int saved_errno = errno;
    ::close(fd);
    throw std::runtime_error("cannot stat eviction target " + path + ": " +
                             std::strerror(saved_errno));
  }
  const int64_t file_size = static_cast<int64_t>(file_stat.st_size);
  const int64_t end = std::min(file_size, offset + size);
  const int64_t page_size = system_page_size();
  const int64_t page_start = offset - (offset % page_size);
  const int64_t page_end =
      ((std::max(offset, end) + page_size - 1) / page_size) * page_size;
  if (end > offset) {
    const int rc =
        ::posix_fadvise(fd, page_start, page_end - page_start,
                        POSIX_FADV_DONTNEED);
    if (rc != 0) {
      ::close(fd);
      throw std::runtime_error("posix_fadvise(DONTNEED) failed for " + path +
                               ": " + std::strerror(rc));
    }
  }
  ::close(fd);
}

CacheControlOutcome control_page_cache(const std::string& action,
                                       const std::string& path, int64_t offset,
                                       int64_t size) {
  const auto start = std::chrono::steady_clock::now();
  CacheControlOutcome outcome;
  outcome.action = action;
  outcome.before = inspect_cache_residency(path, offset, size);
  if (action == "evict") {
    evict_file_cache(path, offset, size);
  } else if (action == "warm") {
    warm_file_cache(path, offset, size);
  } else if (action != "inspect") {
    throw std::runtime_error("unknown cache action " + action);
  }
  outcome.after = inspect_cache_residency(path, offset, size);
  outcome.elapsed_us = elapsed_us(start);
  return outcome;
}

template <typename T>
struct aligned_allocator {
  using value_type = T;
  T* allocate(std::size_t num) {
    void* ptr = nullptr;
    if (posix_memalign(&ptr, 4096, num * sizeof(T))) {
      throw std::bad_alloc();
    }
    return reinterpret_cast<T*>(ptr);
  }
  void deallocate(T* p, std::size_t) { free(p); }
};

std::vector<cl::Device> get_xil_devices() {
  cl_int err = CL_SUCCESS;
  std::vector<cl::Platform> platforms;
  OCL_CHECK(err, err = cl::Platform::get(&platforms));
  for (auto& platform : platforms) {
    std::string name;
    OCL_CHECK(err, name = platform.getInfo<CL_PLATFORM_NAME>(&err));
    if (name != "Xilinx") {
      continue;
    }
    std::vector<cl::Device> devices;
    OCL_CHECK(err, err = platform.getDevices(CL_DEVICE_TYPE_ACCELERATOR, &devices));
    return devices;
  }
  return {};
}

std::string read_binary_file(const std::string& path) {
  std::ifstream in(path, std::ios::binary);
  if (!in) {
    throw std::runtime_error("cannot open xclbin " + path);
  }
  std::ostringstream ss;
  ss << in.rdbuf();
  return ss.str();
}

struct ComputeRequest {
  std::string operation;
  std::string data_file;
  int64_t offset = 0;
  int64_t size = 0;

  // Operator parameters (top-k, record size, query descriptor, logical base
  // offset) forwarded by the volume server.
  std::map<std::string, std::string> params;

  // Aligned read window sent by SeaweedFS (v2 protocol). Negative means the
  // field was absent, in which case the agent recomputes the window itself.
  int64_t read_offset = -1;
  int64_t read_size = -1;
  int64_t payload_shift = -1;
};

std::string json_string(const std::string& body, const std::string& key) {
  const std::string needle = "\"" + key + "\"";
  std::size_t p = body.find(needle);
  if (p == std::string::npos) return "";
  p = body.find(':', p + needle.size());
  if (p == std::string::npos) return "";
  p = body.find('"', p);
  if (p == std::string::npos) return "";
  ++p;
  std::size_t end = body.find('"', p);
  if (end == std::string::npos) return "";
  return body.substr(p, end - p);
}

int64_t json_int(const std::string& body, const std::string& key) {
  const std::string needle = "\"" + key + "\"";
  std::size_t p = body.find(needle);
  if (p == std::string::npos) return 0;
  p = body.find(':', p + needle.size());
  if (p == std::string::npos) return 0;
  return std::strtoll(body.c_str() + p + 1, nullptr, 10);
}

// json_int_or returns fallback when the key is absent, so "0" and "missing"
// stay distinguishable for the optional aligned-window fields.
int64_t json_int_or(const std::string& body, const std::string& key,
                    int64_t fallback) {
  const std::string needle = "\"" + key + "\"";
  if (body.find(needle) == std::string::npos) return fallback;
  return json_int(body, key);
}

// json_string_map parses a flat {"key":"value"} object, which is all the
// operator parameter channel needs.
std::map<std::string, std::string> json_string_map(const std::string& body,
                                                   const std::string& key) {
  std::map<std::string, std::string> out;
  const std::string needle = "\"" + key + "\"";
  std::size_t position = body.find(needle);
  if (position == std::string::npos) return out;
  position = body.find('{', position + needle.size());
  if (position == std::string::npos) return out;
  const std::size_t end = body.find('}', position);
  if (end == std::string::npos) return out;
  const std::string inner = body.substr(position + 1, end - position - 1);

  std::size_t cursor = 0;
  while (true) {
    const std::size_t key_start = inner.find('"', cursor);
    if (key_start == std::string::npos) break;
    const std::size_t key_end = inner.find('"', key_start + 1);
    if (key_end == std::string::npos) break;
    const std::size_t colon = inner.find(':', key_end);
    if (colon == std::string::npos) break;
    const std::size_t value_start = inner.find('"', colon);
    if (value_start == std::string::npos) break;
    const std::size_t value_end = inner.find('"', value_start + 1);
    if (value_end == std::string::npos) break;
    out[inner.substr(key_start + 1, key_end - key_start - 1)] =
        inner.substr(value_start + 1, value_end - value_start - 1);
    cursor = value_end + 1;
  }
  return out;
}

std::string param_string(const std::map<std::string, std::string>& params,
                        const std::string& name) {
  const auto it = params.find(name);
  return it == params.end() ? std::string() : it->second;
}

int64_t param_int64(const std::map<std::string, std::string>& params,
                    const std::string& name, int64_t fallback) {
  const auto it = params.find(name);
  if (it == params.end() || it->second.empty()) return fallback;
  return std::strtoll(it->second.c_str(), nullptr, 10);
}

ComputeRequest parse_request(const std::string& body) {
  ComputeRequest req;
  req.operation = json_string(body, "operation");
  req.data_file = json_string(body, "data_file");
  req.offset = json_int(body, "offset");
  req.size = json_int(body, "size");
  req.params = json_string_map(body, "params");
  req.read_offset = json_int_or(body, "read_offset", -1);
  req.read_size = json_int_or(body, "read_size", -1);
  req.payload_shift = json_int_or(body, "payload_shift", -1);
  if (req.operation.empty() || req.data_file.empty() || req.size < 0) {
    throw std::runtime_error("invalid compute request");
  }
  return req;
}

class OpenClRuntime {
 public:
  explicit OpenClRuntime(const std::string& xclbin_path,
                          const std::string& topk_xclbin_path = "") {
    auto devices = get_xil_devices();
    if (devices.empty()) {
      throw std::runtime_error("no Xilinx accelerator device found");
    }
    device_ = devices[0];
    cl_int err = CL_SUCCESS;
    context_ = std::make_unique<cl::Context>(device_, nullptr, nullptr, nullptr, &err);
    if (err != CL_SUCCESS) throw std::runtime_error("create context failed");
    queue_ = std::make_unique<cl::CommandQueue>(
        *context_, device_, CL_QUEUE_PROFILING_ENABLE, &err);
    if (err != CL_SUCCESS) throw std::runtime_error("create command queue failed");

    const std::string selected_xclbin =
        topk_xclbin_path.empty() ? xclbin_path : topk_xclbin_path;
    const std::string blob = read_binary_file(selected_xclbin);
    const cl_device_id dev_id = device_();
    const unsigned char* image = reinterpret_cast<const unsigned char*>(blob.data());
    const size_t image_len = blob.size();
    cl_int binary_status = CL_SUCCESS;
    cl_program raw = ::clCreateProgramWithBinary(
        (*context_)(), 1, &dev_id, &image_len, &image, &binary_status, &err);
    if (err != CL_SUCCESS || raw == nullptr) {
      throw std::runtime_error("create program from binary failed");
    }
    err = ::clBuildProgram(raw, 1, &dev_id, "", nullptr, nullptr);
    if (err != CL_SUCCESS) {
      size_t log_len = 0;
      ::clGetProgramBuildInfo(raw, dev_id, CL_PROGRAM_BUILD_LOG, 0, nullptr, &log_len);
      std::string log(log_len > 0 ? log_len : 1, '\0');
      if (log_len > 0) {
        ::clGetProgramBuildInfo(raw, dev_id, CL_PROGRAM_BUILD_LOG, log_len, &log[0], nullptr);
      }
      throw std::runtime_error("build program failed: " + log);
    }
    program_ = std::make_unique<cl::Program>(raw, false);

    if (!topk_xclbin_path.empty()) {
      cl::Kernel topk_probe(*program_, "real_image_topk", &err);
      if (err != CL_SUCCESS) {
        throw std::runtime_error(
            "kernel real_image_topk not found in " + topk_xclbin_path);
      }
      cl_uint topk_args = 0;
      if (topk_probe.getInfo(CL_KERNEL_NUM_ARGS, &topk_args) != CL_SUCCESS ||
          topk_args != 8) {
        throw std::runtime_error(
            "real_image_topk xclbin has unexpected argument count");
      }
      topk_ready_ = true;
      file_sum_ready_ = false;
      kernel_arg_count_ = kKernelArgsV2;
      return;
    }

    cl::Kernel probe(*program_, "file_sum64", &err);
    if (err != CL_SUCCESS) {
      throw std::runtime_error("kernel file_sum64 not found in xclbin");
    }
    cl_uint arg_count = 0;
    if (probe.getInfo(CL_KERNEL_NUM_ARGS, &arg_count) != CL_SUCCESS) {
      throw std::runtime_error("cannot query file_sum64 argument count");
    }
    if (arg_count != kKernelArgsV1 && arg_count != kKernelArgsV2) {
      throw std::runtime_error(
          "file_sum64 takes " + std::to_string(arg_count) +
          " arguments, expected 3 (v1) or 5 (v2); rebuild agent and xclbin together");
    }
    kernel_arg_count_ = static_cast<int>(arg_count);
    file_sum_ready_ = true;

  }

  int kernel_arg_count() const { return kernel_arg_count_; }
  bool topk_ready() const { return topk_ready_; }
  bool file_sum_ready() const { return file_sum_ready_; }
  bool self_check_enabled() const { return self_check_; }
  int fault_remaining() const { return fault_remaining_; }
  const AgentStats& stats() const { return stats_; }
  void set_cache_policy(CachePolicy policy) { cache_policy_ = policy; }
  void set_memory_path(MemoryPath path) { memory_path_ = path; }
  void arm_fault(const std::string& mode, int count) {
    fault_mode_ = mode;
    fault_remaining_ = count > 0 ? count : 1;
  }

  std::string next_fault() {
    if (fault_remaining_ <= 0) return "";
    --fault_remaining_;
    return fault_mode_;
  }
  void set_self_check(bool enabled) { self_check_ = enabled; }
  CachePolicy cache_policy() const { return cache_policy_; }
  MemoryPath memory_path() const { return memory_path_; }

  // Reads the fixed header that precedes the payload.
  csd::NeedleHeader read_needle_header(int fd, int64_t payload_offset) {
    if (payload_offset < csd::kNeedleHeaderSize) {
      throw StaleRangeError("payload offset " + std::to_string(payload_offset) +
                            " has no room for a needle header");
    }
    uint8_t raw[csd::kNeedleHeaderSize];
    const ssize_t got = csd::read_fully_at(fd, raw, csd::kNeedleHeaderSize,
                                           payload_offset - csd::kNeedleHeaderSize);
    if (got != csd::kNeedleHeaderSize) {
      throw StaleRangeError("cannot read the needle header at offset " +
                            std::to_string(payload_offset - csd::kNeedleHeaderSize));
    }
    return csd::parse_needle_header(raw);
  }

  // Validates the header against what the volume told us to expect.
  csd::NeedleHeader validate_needle_header(int fd, const ComputeRequest& req) {
    const csd::NeedleHeader header = read_needle_header(fd, req.offset);
    const auto cookie = req.params.find("ncookie");
    if (cookie != req.params.end() && !cookie->second.empty() &&
        std::strtoul(cookie->second.c_str(), nullptr, 10) != header.cookie) {
      throw StaleRangeError("cookie mismatch at offset " + std::to_string(req.offset) +
                            " (expected " + cookie->second + ", found " +
                            std::to_string(header.cookie) + ")");
    }
    const auto needle_id = req.params.find("nid");
    if (needle_id != req.params.end() && !needle_id->second.empty() &&
        std::strtoull(needle_id->second.c_str(), nullptr, 10) != header.id) {
      throw StaleRangeError("needle id mismatch at offset " + std::to_string(req.offset));
    }
    const auto expected_size = req.params.find("csize");
    if (expected_size != req.params.end() && !expected_size->second.empty() &&
        std::strtoll(expected_size->second.c_str(), nullptr, 10) !=
            static_cast<int64_t>(header.payload_size)) {
      throw StaleRangeError("payload size mismatch at offset " + std::to_string(req.offset) +
                            " (expected " + expected_size->second + ", found " +
                            std::to_string(header.payload_size) + ")");
    }
    return header;
  }

  // Runs one compute request and reports the device-side cost breakdown.
  ComputeOutcome sum_range(const ComputeRequest& req) {
    if (req.operation != "rawsum64" && req.operation != "file_sum64" &&
        req.operation != "img_topk" &&
        req.operation != "real_image_topk") {
      throw std::runtime_error("unsupported operation " + req.operation);
    }
    ComputeOutcome outcome;
    if (req.size == 0) {
      outcome.result = "0";
      outcome.memory_path = memory_path_name(memory_path_);
      return outcome;
    }
    if (req.size < 0 || req.offset < 0) {
      throw std::runtime_error("invalid range: negative offset or size");
    }
    outcome.aligned_kernel = (kernel_arg_count_ == kKernelArgsV2);
    outcome.memory_path = memory_path_name(memory_path_);
    const auto request_start = std::chrono::steady_clock::now();

    // The v2 kernel can skip a leading shift inside an aligned window; the v1
    // kernel cannot, so it must be fed a buffer that starts exactly at the
    // payload - which is exactly why v1 cannot use O_DIRECT for needle data.
    csd::AlignedWindow window =
        csd::plan_aligned_window(req.offset, req.size, csd::kReadAlignment);

    if (req.read_size > 0) {
      const csd::AlignedWindow declared{req.read_offset, req.read_size,
                                        req.payload_shift};
      if (!csd::covers(declared, req.offset, req.size)) {
        // The agent owns its own device constraints: recompute and warn rather
        // than compute a wrong answer over a window that does not cover the
        // payload.
        ++stats_.window_mismatches;
        std::cerr << "csd_agent: ignoring inconsistent aligned window from "
                     "volume server (declared read_offset="
                  << req.read_offset << " read_size=" << req.read_size
                  << " payload_shift=" << req.payload_shift
                  << ", recomputed read_offset=" << window.read_offset
                  << " read_size=" << window.read_size
                  << " payload_shift=" << window.payload_shift << ")\n";
      }
    }
    if (!outcome.aligned_kernel) {
      ++stats_.legacy_paths;
      window = csd::AlignedWindow{req.offset, req.size, 0};
      outcome.path = "legacy";
    }
    outcome.read_offset = window.read_offset;
    outcome.read_size = window.read_size;
    outcome.payload_shift = window.payload_shift;

    cl_int err = CL_SUCCESS;
    const std::size_t byte_count = static_cast<std::size_t>(window.read_size);

    // E2 compares two memory placements under otherwise identical operator and
    // cache policy settings:
    //   * P2P: read straight into an FPGA device-memory mapping;
    //   * XRT host buffer: read into aligned host memory and migrate through
    //     enqueueMigrateMemObjects before launching the kernel.
    struct Unmapper {
      cl::CommandQueue* queue;
      cl::Buffer* buffer;
      void* ptr;
      bool active;
      ~Unmapper() {
        if (!active) return;
        try {
          queue->enqueueUnmapMemObject(*buffer, ptr);
          queue->finish();
        } catch (...) {
          // Do not throw from an error-unwind destructor.
        }
      }
    };

    std::unique_ptr<cl::Buffer> input;
    std::vector<uint8_t, aligned_allocator<uint8_t>> host_input;
    unsigned char* read_dst = nullptr;
    unsigned char* p2p = nullptr;
    Unmapper unmapper{queue_.get(), nullptr, nullptr, false};
    if (memory_path_ == MemoryPath::P2P) {
      cl_mem_ext_ptr_t ext{};
      ext.flags = XCL_MEM_EXT_P2P_BUFFER;
      input = std::make_unique<cl::Buffer>(
          *context_, CL_MEM_READ_WRITE | CL_MEM_EXT_PTR_XILINX,
          byte_count, &ext, &err);
      if (err != CL_SUCCESS) {
        throw std::runtime_error("create P2P input buffer failed");
      }
      p2p = static_cast<unsigned char*>(queue_->enqueueMapBuffer(
          *input, CL_TRUE, CL_MAP_WRITE, 0, byte_count, nullptr, nullptr,
          &err));
      if (p2p == nullptr || err != CL_SUCCESS) {
        throw std::runtime_error("map P2P input buffer failed");
      }
      read_dst = p2p;
      unmapper.buffer = input.get();
      unmapper.ptr = p2p;
      unmapper.active = true;
    } else {
      host_input.resize(byte_count);
      input = std::make_unique<cl::Buffer>(
          *context_, CL_MEM_READ_ONLY | CL_MEM_USE_HOST_PTR,
          byte_count, host_input.data(), &err);
      if (err != CL_SUCCESS) {
        throw std::runtime_error("create XRT host input buffer failed");
      }
      read_dst = host_input.data();
    }

    int fd = ::open(req.data_file.c_str(), O_RDONLY);
    if (fd < 0) {
      throw std::runtime_error("cannot open data file " + req.data_file);
    }

    // The rounded-up window can run past the end of the volume .dat file, since
    // the file ends exactly at the last needle's last byte. Those trailing bytes
    // are never part of the payload, so read what exists and leave the rest of
    // the buffer untouched. Only a payload that is itself incomplete is an error.
    struct stat file_stat {};
    if (::fstat(fd, &file_stat) != 0) {
      ::close(fd);
      throw std::runtime_error("cannot stat data file " + req.data_file);
    }
    const int64_t available =
        csd::available_in_window(window, static_cast<int64_t>(file_stat.st_size));
    if (!csd::payload_within_available(window, req.size, available)) {
      ::close(fd);
      ++stats_.short_reads;
      throw std::runtime_error(
          "needle payload is truncated: " + req.data_file + " has " +
          std::to_string(available) + " of " +
          std::to_string(window.payload_shift + req.size) +
          " bytes needed at window offset " +
          std::to_string(window.read_offset));
    }

    // O_DIRECT needs an aligned file offset, an aligned length and an aligned
    // buffer address. The window start is aligned by construction; the length
    // must be trimmed to whole blocks, and the sub-block tail is read buffered.
    const int64_t direct_len = available - (available % csd::kReadAlignment);
    const bool window_aligned =
        window.read_offset % csd::kReadAlignment == 0 && direct_len > 0 &&
        reinterpret_cast<uintptr_t>(read_dst) % csd::kReadAlignment == 0;
    // Keep a buffered descriptor open as well: an O_DIRECT descriptor rejects
    // the sub-block tail read with EINVAL, so the tail must go through a normal
    // descriptor.
    int fd_direct = -1;
    if (window_aligned && cache_policy_ != CachePolicy::Buffered) {
      fd_direct = ::open(req.data_file.c_str(), O_RDONLY | O_DIRECT);
    }
    const bool direct_available = fd_direct >= 0 && direct_len > 0;

    // Adaptive data path selection. mincore inspects page residency without
    // copying into the destination. This matters for P2P mappings because
    // preadv2(RWF_NOWAIT) into an MMIO-mapped device buffer can be rejected by
    // the kernel even when the source file is resident in the page cache.
    bool served_from_cache = false;
    if (cache_policy_ == CachePolicy::Auto) {
      const auto probe_start = std::chrono::steady_clock::now();
      try {
        const CacheResidency residency = inspect_cache_residency(
            req.data_file, window.read_offset, available);
        outcome.probe_ms = elapsed_ms(probe_start);
        outcome.probe_us = elapsed_us(probe_start);
        if (residency.resident) {
          served_from_cache = true;
          outcome.cache_hit = true;
          ++stats_.cache_hits;
        } else if (residency.resident_pages > 0) {
          ++stats_.cache_partial;
        } else {
          ++stats_.cache_misses;
        }
      } catch (const std::exception&) {
        outcome.probe_ms = elapsed_ms(probe_start);
        outcome.probe_us = elapsed_us(probe_start);
        ++stats_.probe_errors;
      }
    }

    // M1: the range must still belong to the needle the volume resolved.
    csd::NeedleHeader header_before;
    if (self_check_) {
      try {
        header_before = validate_needle_header(fd, req);
      } catch (const StaleRangeError&) {
        ++stats_.stale_ranges;
        throw;
      }
    }

    const auto read_start = std::chrono::steady_clock::now();
    ssize_t got = 0;
    if (served_from_cache) {
      outcome.path = "cache";
      outcome.direct = false;
      got = csd::read_fully_at(fd, read_dst, static_cast<size_t>(available),
                               window.read_offset);
    } else if (direct_available) {
      outcome.path = "direct";
      outcome.direct = true;
      ++stats_.direct_hits;
      got = csd::read_fully_at(fd_direct, read_dst,
                               static_cast<size_t>(direct_len),
                               window.read_offset);
      if (got == direct_len && available > direct_len) {
        const ssize_t tail = csd::read_fully_at(
            fd, read_dst + direct_len,
            static_cast<size_t>(available - direct_len),
            window.read_offset + direct_len);
        got = tail < 0 ? tail : got + tail;
      }
    } else {
      outcome.direct = false;
      if (cache_policy_ != CachePolicy::Buffered) {
        ++stats_.direct_misses;
      }
      got = csd::read_fully_at(fd, read_dst, static_cast<size_t>(available),
                               window.read_offset);
    }
    if (outcome.path.empty()) {
      outcome.path = outcome.direct ? "direct" : "buffered";
    }
    outcome.read_us = elapsed_us(read_start);
    outcome.read_ms = outcome.read_us / 1000;
    outcome.read_bytes = got;

    const std::string injected_fault = next_fault();

    if (self_check_) {
      // Re-read the header: a change means the range was moved or reused while
      // the payload was being read, so the bytes just read must be discarded.
      csd::NeedleHeader header_after;
      bool changed = false;
      if (injected_fault == "mutate-on-read") changed = true;
      try {
        header_after = read_needle_header(fd, req.offset);
      } catch (const StaleRangeError&) {
        changed = true;
      }
      ++stats_.header_checks;
      if (changed || !(header_after == header_before)) {
        ++stats_.stale_ranges;
        if (fd_direct >= 0) {
          ::close(fd_direct);
        }
        ::close(fd);
        throw StaleRangeError("needle header changed during the read at offset " +
                              std::to_string(req.offset));
      }
    }
    if (fd_direct >= 0) {
      ::close(fd_direct);
    }
    ::close(fd);
    if (got != static_cast<ssize_t>(available)) {
      ++stats_.short_reads;
      throw std::runtime_error("short read of " + req.data_file + ": wanted " +
                               std::to_string(available) + " bytes at offset " +
                               std::to_string(window.read_offset) + ", got " +
                               std::to_string(got));
    }

    // The legacy in-host top-k fallback consumes the mapped host view
    // directly, so it must run before a P2P mapping is unmapped.
    if (req.operation == "img_topk") {
      const auto query_it = req.params.find("q");
      if (query_it == req.params.end()) {
        ++stats_.short_reads;  // counted as a rejected request
        throw std::runtime_error("img_topk requires a query descriptor q");
      }
      int32_t query[csd::kDescriptorDims];
      csd::decode_query_descriptor(query_it->second, query);
      const int k = static_cast<int>(param_int64(req.params, "k", 5));
      const int64_t record_size =
          param_int64(req.params, "rec", csd::kImageRecordSize);
      const int64_t base = param_int64(req.params, "base_off", 0);
      const auto kernel_start = std::chrono::steady_clock::now();
      outcome.result = csd::image_topk(
          read_dst + window.payload_shift, base, req.size, record_size, query, k);
      outcome.kernel_us = elapsed_us(kernel_start);
      outcome.kernel_ms = outcome.kernel_us / 1000;
      outcome.path += "+hosttopk";
      outcome.total_us = elapsed_us(request_start);
      return outcome;
    }

    if (memory_path_ == MemoryPath::P2P) {
      OCL_CHECK(err, err = queue_->enqueueUnmapMemObject(*input, p2p));
      unmapper.active = false;
    }

    if (memory_path_ == MemoryPath::XrtHost) {
      const auto h2d_start = std::chrono::steady_clock::now();
      OCL_CHECK(err, err = queue_->enqueueMigrateMemObjects({*input}, 0));
      OCL_CHECK(err, err = queue_->finish());
      outcome.h2d_us = elapsed_us(h2d_start);
      outcome.h2d_ms = outcome.h2d_us / 1000;
    }

    // Real-image top-k now runs as a separate synthesised FPGA kernel. The
    // payload remains in device global memory; only the query descriptor and
    // small top-k outputs cross through the second memory bundle.
    if (req.operation == "real_image_topk") {
      if (!topk_ready_) {
        throw std::runtime_error(
            "real_image_topk requires a loaded FPGA top-k xclbin");
      }
      const auto query_it = req.params.find("q");
      if (query_it == req.params.end()) {
        ++stats_.short_reads;
        throw std::runtime_error("real_image_topk requires a query descriptor q");
      }
      int32_t query[csd::kRealImageDescriptorDims];
      csd::decode_real_image_query(query_it->second, query);
      const int requested_k =
          static_cast<int>(param_int64(req.params, "k", 5));
      const int64_t record_size =
          param_int64(req.params, "rec", csd::kRealImageRecordSize);
      const int64_t base = param_int64(req.params, "base_off", 0);
      if (record_size != csd::kRealImageRecordSize ||
          base % record_size != 0 || window.payload_shift > UINT32_MAX) {
        throw std::runtime_error("invalid real_image_topk geometry");
      }
      const uint32_t record_count =
          static_cast<uint32_t>(req.size / record_size);
      if (requested_k > csd::kRealImageTopKMax) {
        throw std::runtime_error(
            "real_image_topk FPGA supports k up to " +
            std::to_string(csd::kRealImageTopKMax));
      }
      const uint32_t limit = std::min<uint32_t>(
          record_count, static_cast<uint32_t>(requested_k > 0 ? requested_k : 5));
      if (limit == 0) {
        outcome.path += "+fpga-real-image-topk-empty";
        outcome.snapshot = param_string(req.params, "snap");
        outcome.total_us = elapsed_us(request_start);
        return outcome;
      }

      std::vector<int32_t, aligned_allocator<int32_t>> query_host(
          query, query + csd::kRealImageDescriptorDims);
      std::vector<uint64_t, aligned_allocator<uint64_t>> out_index(
          csd::kRealImageTopKMax, 0);
      std::vector<uint64_t, aligned_allocator<uint64_t>> out_distance(
          csd::kRealImageTopKMax, UINT64_MAX);
      cl::Buffer query_buffer(
          *context_, CL_MEM_READ_ONLY | CL_MEM_USE_HOST_PTR,
          query_host.size() * sizeof(int32_t), query_host.data(), &err);
      if (err != CL_SUCCESS) throw std::runtime_error("create query buffer failed");
      cl::Buffer index_buffer(
          *context_, CL_MEM_WRITE_ONLY | CL_MEM_USE_HOST_PTR,
          out_index.size() * sizeof(uint64_t), out_index.data(), &err);
      if (err != CL_SUCCESS) throw std::runtime_error("create index buffer failed");
      cl::Buffer distance_buffer(
          *context_, CL_MEM_WRITE_ONLY | CL_MEM_USE_HOST_PTR,
          out_distance.size() * sizeof(uint64_t), out_distance.data(), &err);
      if (err != CL_SUCCESS) throw std::runtime_error("create distance buffer failed");

      cl::Kernel kernel(*program_, "real_image_topk", &err);
      if (err != CL_SUCCESS) throw std::runtime_error("create real-image kernel failed");
      unsigned arg = 0;
      OCL_CHECK(err, err = kernel.setArg(arg++, *input));
      OCL_CHECK(err, err = kernel.setArg(
                          arg++, static_cast<uint32_t>(window.payload_shift)));
      OCL_CHECK(err, err = kernel.setArg(arg++, record_count));
      OCL_CHECK(err, err = kernel.setArg(
                          arg++, static_cast<uint64_t>(base / record_size)));
      OCL_CHECK(err, err = kernel.setArg(arg++, query_buffer));
      OCL_CHECK(err, err = kernel.setArg(arg++, limit));
      OCL_CHECK(err, err = kernel.setArg(arg++, index_buffer));
      OCL_CHECK(err, err = kernel.setArg(arg++, distance_buffer));

      const auto kernel_start = std::chrono::steady_clock::now();
      OCL_CHECK(err, err = queue_->enqueueMigrateMemObjects(
                          {query_buffer}, 0));
      OCL_CHECK(err, err = queue_->enqueueTask(kernel));
      OCL_CHECK(err, err = queue_->enqueueMigrateMemObjects(
                          {index_buffer, distance_buffer},
                          CL_MIGRATE_MEM_OBJECT_HOST));
      OCL_CHECK(err, err = queue_->finish());
      outcome.kernel_us = elapsed_us(kernel_start);
      outcome.kernel_ms = outcome.kernel_us / 1000;
      for (uint32_t i = 0; i < limit; ++i) {
        if (i != 0) outcome.result += ",";
        outcome.result += std::to_string(out_index[i]) + ":" +
                          std::to_string(out_distance[i]);
      }
      outcome.path += "+fpga-real-image-topk";
      outcome.snapshot = param_string(req.params, "snap");
      outcome.total_us = elapsed_us(request_start);
      return outcome;
    }

    if (!file_sum_ready_) {
      throw std::runtime_error("file_sum64 is not loaded in this agent mode");
    }

    std::vector<uint64_t, aligned_allocator<uint64_t>> result(1, 0);
    cl::Buffer output(*context_, CL_MEM_WRITE_ONLY | CL_MEM_USE_HOST_PTR,
                      sizeof(uint64_t), result.data(), &err);
    if (err != CL_SUCCESS) throw std::runtime_error("create output buffer failed");

    cl::Kernel kernel(*program_, "file_sum64", &err);
    if (err != CL_SUCCESS) throw std::runtime_error("create kernel failed");
    unsigned arg = 0;
    OCL_CHECK(err, err = kernel.setArg(arg++, *input));
    OCL_CHECK(err, err = kernel.setArg(arg++, static_cast<uint32_t>(byte_count)));
    if (outcome.aligned_kernel) {
      OCL_CHECK(err, err = kernel.setArg(
                          arg++, static_cast<uint32_t>(window.payload_shift)));
      OCL_CHECK(err, err = kernel.setArg(
                          arg++, static_cast<uint32_t>(req.size)));
    }
    OCL_CHECK(err, err = kernel.setArg(arg++, output));

    const auto kernel_start = std::chrono::steady_clock::now();
    OCL_CHECK(err, err = queue_->enqueueTask(kernel));
    OCL_CHECK(err, err = queue_->enqueueMigrateMemObjects({output},
                                                         CL_MIGRATE_MEM_OBJECT_HOST));
    OCL_CHECK(err, err = queue_->finish());
    outcome.kernel_us = elapsed_us(kernel_start);
    outcome.kernel_ms = outcome.kernel_us / 1000;
    outcome.result = std::to_string(result[0]);
    outcome.snapshot = param_string(req.params, "snap");
    outcome.total_us = elapsed_us(request_start);
    return outcome;
  }

 private:
  cl::Device device_;
  std::unique_ptr<cl::Context> context_;
  std::unique_ptr<cl::CommandQueue> queue_;
  std::unique_ptr<cl::Program> program_;
  bool topk_ready_ = false;
  bool file_sum_ready_ = false;
  std::string fault_mode_;
  int fault_remaining_ = 0;
  int kernel_arg_count_ = 0;
  CachePolicy cache_policy_ = CachePolicy::Auto;
  MemoryPath memory_path_ = MemoryPath::P2P;
  bool self_check_ = true;
  AgentStats stats_;
};

bool send_all(int fd, const std::string& data) {
  std::size_t sent = 0;
  while (sent < data.size()) {
    const ssize_t n = ::send(fd, data.data() + sent, data.size() - sent, MSG_NOSIGNAL);
    if (n <= 0) return false;
    sent += static_cast<std::size_t>(n);
  }
  return true;
}

void respond(int fd, int status, const std::string& body) {
  std::ostringstream head;
  head << "HTTP/1.1 " << status << " " << (status == 200 ? "OK" : "Error")
       << "\r\nContent-Type: application/json\r\nContent-Length: "
       << body.size() << "\r\nConnection: close\r\n\r\n";
  send_all(fd, head.str() + body);
}

int create_listener(const std::string& endpoint) {
  const std::size_t colon = endpoint.rfind(':');
  const std::string host = endpoint.substr(0, colon);
  const int port = std::stoi(endpoint.substr(colon + 1));

  addrinfo hints{};
  hints.ai_family = AF_UNSPEC;
  hints.ai_socktype = SOCK_STREAM;
  hints.ai_flags = AI_PASSIVE;
  addrinfo* result = nullptr;
  const std::string port_str = std::to_string(port);
  if (getaddrinfo(host.empty() ? nullptr : host.c_str(), port_str.c_str(),
                  &hints, &result) != 0) {
    throw std::runtime_error("cannot resolve listen address " + endpoint);
  }
  int listen_fd = -1;
  for (addrinfo* ai = result; ai; ai = ai->ai_next) {
    listen_fd = ::socket(ai->ai_family, ai->ai_socktype, ai->ai_protocol);
    if (listen_fd < 0) continue;
    int one = 1;
    ::setsockopt(listen_fd, SOL_SOCKET, SO_REUSEADDR, &one, sizeof(one));
    if (::bind(listen_fd, ai->ai_addr, ai->ai_addrlen) == 0) break;
    ::close(listen_fd);
    listen_fd = -1;
  }
  freeaddrinfo(result);
  if (listen_fd < 0 || ::listen(listen_fd, 16) != 0) {
    throw std::runtime_error("cannot listen on " + endpoint);
  }
  return listen_fd;
}

std::string request_query_value(const std::string& raw, const std::string& key) {
  const std::size_t line_end = raw.find("\r\n");
  const std::string line = raw.substr(0, line_end);
  const std::size_t q = line.find('?');
  if (q == std::string::npos) return "";
  std::size_t cursor = q + 1;
  while (cursor <= line.size()) {
    const std::size_t amp = line.find('&', cursor);
    const std::string item = line.substr(
        cursor, amp == std::string::npos ? std::string::npos : amp - cursor);
    const std::size_t eq = item.find('=');
    if ((eq == std::string::npos ? item : item.substr(0, eq)) == key) {
      return eq == std::string::npos ? "" : item.substr(eq + 1);
    }
    if (amp == std::string::npos) break;
    cursor = amp + 1;
  }
  return "";
}

std::string cache_residency_json(const CacheResidency& residency) {
  std::ostringstream out;
  out << "{\"resident\":" << (residency.resident ? "true" : "false")
      << ",\"resident_pages\":" << residency.resident_pages
      << ",\"total_pages\":" << residency.total_pages
      << ",\"page_size\":" << residency.page_size
      << ",\"offset\":" << residency.offset
      << ",\"size\":" << residency.size << "}";
  return out.str();
}

void handle_client(int client_fd, OpenClRuntime& runtime) {
  std::string raw;
  char buf[4096];
  for (;;) {
    const ssize_t n = ::recv(client_fd, buf, sizeof(buf), 0);
    if (n <= 0) break;
    raw.append(buf, static_cast<std::size_t>(n));
    const std::size_t header_end = raw.find("\r\n\r\n");
    if (header_end == std::string::npos) continue;

    std::size_t body_start = header_end + 4;
    std::size_t content_length = 0;
    const std::size_t cl = raw.find("Content-Length:");
    if (cl != std::string::npos) {
      content_length = static_cast<std::size_t>(
          std::strtoull(raw.c_str() + cl + 15, nullptr, 10));
    }
    while (raw.size() < body_start + content_length) {
      const ssize_t m = ::recv(client_fd, buf, sizeof(buf), 0);
      if (m <= 0) break;
      raw.append(buf, static_cast<std::size_t>(m));
    }
    const std::string body = raw.substr(body_start, content_length);
    if (raw.find("/v1/fault") != std::string::npos) {
      const std::string mode = request_query_value(raw, "mode");
      const std::string count_text = request_query_value(raw, "count");
      const int count = count_text.empty()
                            ? 1
                            : static_cast<int>(std::strtol(
                                  count_text.c_str(), nullptr, 10));
      runtime.arm_fault(mode, count);
      respond(client_fd, 200,
              "{\"armed\":true,\"mode\":\"" + mode +
                  "\",\"count\":" + std::to_string(count) + "}");
      break;
    }
    if (raw.find("/v1/stats") != std::string::npos) {
      const AgentStats& stats = runtime.stats();
      std::ostringstream response;
      response << "{\"self_check\":"
               << (runtime.self_check_enabled() ? "true" : "false")
               << ",\"cache_policy\":\"" << cache_policy_name(runtime.cache_policy())
               << "\",\"memory_path\":\"" << memory_path_name(runtime.memory_path())
               << "\",\"stale_ranges\":" << stats.stale_ranges
               << ",\"header_checks\":" << stats.header_checks
               << ",\"direct_hits\":" << stats.direct_hits
               << ",\"direct_misses\":" << stats.direct_misses
               << ",\"cache_hits\":" << stats.cache_hits
               << ",\"cache_misses\":" << stats.cache_misses
               << ",\"cache_partial\":" << stats.cache_partial
               << ",\"probe_errors\":" << stats.probe_errors
               << ",\"fault_remaining\":" << runtime.fault_remaining()
               << "}";
      respond(client_fd, 200, response.str());
      break;
    }
    if (raw.rfind("POST ", 0) == 0 &&
        raw.find("/v1/cache-control") != std::string::npos) {
      try {
        const std::string action = json_string(body, "action");
        const std::string data_file = json_string(body, "file");
        const int64_t offset = json_int(body, "offset");
        const int64_t size = json_int(body, "size");
        if (action.empty() || data_file.empty() || size <= 0 || offset < 0) {
          respond(client_fd, 400,
                  "{\"error\":\"cache-control requires action, file, offset and size\"}");
          break;
        }
        if (action != "warm" && action != "evict" && action != "inspect") {
          respond(client_fd, 400,
                  "{\"error\":\"cache action must be warm, evict or inspect\"}");
          break;
        }
        const CacheControlOutcome outcome =
            control_page_cache(action, data_file, offset, size);
        std::ostringstream response;
        response << "{\"action\":\"" << outcome.action << "\""
                 << ",\"elapsed_us\":" << outcome.elapsed_us
                 << ",\"before\":" << cache_residency_json(outcome.before)
                 << ",\"after\":" << cache_residency_json(outcome.after) << "}";
        respond(client_fd, 200, response.str());
      } catch (const std::exception& e) {
        respond(client_fd, 500,
                "{\"error\":\"" + std::string(e.what()) + "\"}");
      }
      break;
    }
    if (raw.rfind("POST ", 0) == 0 && raw.find("/v1/compute") != std::string::npos) {
      std::string request_snapshot;
      try {
        const ComputeRequest req = parse_request(body);
        request_snapshot = param_string(req.params, "snap");
        const ComputeOutcome outcome = runtime.sum_range(req);
        std::ostringstream response;
        response << "{\"result\":\"" << outcome.result << "\""
                 << ",\"read_offset\":" << outcome.read_offset
                 << ",\"read_size\":" << outcome.read_size
                 << ",\"payload_shift\":" << outcome.payload_shift
                 << ",\"read_bytes\":" << outcome.read_bytes
                 << ",\"read_us\":" << outcome.read_us
                 << ",\"read_ms\":" << outcome.read_ms
                 << ",\"h2d_us\":" << outcome.h2d_us
                 << ",\"h2d_ms\":" << outcome.h2d_ms
                 << ",\"kernel_us\":" << outcome.kernel_us
                 << ",\"kernel_ms\":" << outcome.kernel_ms
                 << ",\"total_us\":" << outcome.total_us
                 << ",\"direct\":" << (outcome.direct ? "true" : "false")
                 << ",\"cache_hit\":" << (outcome.cache_hit ? "true" : "false")
                 << ",\"memory_path\":\"" << outcome.memory_path << "\""
                 << ",\"snapshot\":\"" << outcome.snapshot << "\""
                 << ",\"path\":\"" << outcome.path << "\""
                 << ",\"probe_ms\":" << outcome.probe_ms
                 << ",\"probe_us\":" << outcome.probe_us
                 << ",\"aligned_kernel\":"
                 << (outcome.aligned_kernel ? "true" : "false") << "}";
        const AgentStats& stats = runtime.stats();
        std::cerr << "csd_agent: size=" << req.size
                  << " window=[" << outcome.read_offset << ","
                  << (outcome.read_offset + outcome.read_size) << ")"
                  << " shift=" << outcome.payload_shift
                  << " kernel=" << (outcome.aligned_kernel ? "v2" : "v1")
                  << " path=" << outcome.path
                  << " memory_path=" << outcome.memory_path
                  << " direct=" << (outcome.direct ? "yes" : "no")
                  << " cache_hit=" << (outcome.cache_hit ? "yes" : "no")
                  << " probe_ms=" << outcome.probe_ms
                  << " probe_us=" << outcome.probe_us
                  << " read_bytes=" << outcome.read_bytes
                  << " read_us=" << outcome.read_us
                  << " read_ms=" << outcome.read_ms
                  << " h2d_us=" << outcome.h2d_us
                  << " h2d_ms=" << outcome.h2d_ms
                  << " kernel_us=" << outcome.kernel_us
                  << " kernel_ms=" << outcome.kernel_ms
                  << " total_us=" << outcome.total_us
                  << " direct_hits=" << stats.direct_hits
                  << " direct_misses=" << stats.direct_misses
                  << " short_reads=" << stats.short_reads
                  << " cache_hits=" << stats.cache_hits
                  << " cache_misses=" << stats.cache_misses
                  << " cache_partial=" << stats.cache_partial
                  << " probe_errors=" << stats.probe_errors
                  << " stale_ranges=" << stats.stale_ranges
                  << " header_checks=" << stats.header_checks << "\n";
        respond(client_fd, 200, response.str());
      } catch (const StaleRangeError& e) {
        // Detectable inconsistency: the caller must not receive a value.
        respond(client_fd, 409,
                "{\"error\":\"" + std::string(e.what()) +
                    "\",\"stale\":true,\"snapshot\":\"" + request_snapshot + "\"}");
      } catch (const std::exception& e) {
        respond(client_fd, 500, "{\"error\":\"" + std::string(e.what()) + "\"}");
      }
    } else {
      respond(client_fd, 404, "{\"error\":\"not found\"}");
    }
    break;
  }
  ::close(client_fd);
}

}  // namespace

int main(int argc, char** argv) {
  std::string xclbin;
  std::string topk_xclbin;
  std::string listen = "127.0.0.1:18090";
  std::string cache_policy = "auto";
  std::string memory_path = "p2p";
  bool self_check = true;
  for (int i = 1; i < argc; ++i) {
    const std::string arg = argv[i];
    if (arg.rfind("--xclbin=", 0) == 0) {
      xclbin = arg.substr(9);
    } else if (arg.rfind("--topk-xclbin=", 0) == 0) {
      topk_xclbin = arg.substr(14);
    } else if (arg.rfind("--listen=", 0) == 0) {
      listen = arg.substr(9);
    } else if (arg.rfind("--self-check=", 0) == 0) {
      self_check = arg.substr(13) != "false";
    } else if (arg.rfind("--cache-policy=", 0) == 0) {
      cache_policy = arg.substr(15);
    } else if (arg.rfind("--memory-path=", 0) == 0) {
      memory_path = arg.substr(14);
    } else {
      std::cerr << "usage: csd_agent --xclbin=<file> "
                   "[--topk-xclbin=<file>] [--listen=ip:port]"
                   " [--cache-policy=auto|direct|buffered]"
                   " [--memory-path=p2p|xrt-host]\n";
      return 2;
    }
  }
  if (xclbin.empty()) {
    std::cerr << "missing --xclbin\n";
    return 2;
  }

  try {
    OpenClRuntime runtime(xclbin, topk_xclbin);
    runtime.set_self_check(self_check);
    std::cerr << "csd_agent: self_check=" << (self_check ? "on" : "off") << "\n";
    if (cache_policy == "direct") {
      runtime.set_cache_policy(CachePolicy::Direct);
    } else if (cache_policy == "buffered") {
      runtime.set_cache_policy(CachePolicy::Buffered);
    } else if (cache_policy == "auto") {
      runtime.set_cache_policy(CachePolicy::Auto);
    } else {
      std::cerr << "unknown --cache-policy=" << cache_policy
                << " (want auto, direct or buffered)\n";
      return 2;
    }
    if (memory_path == "p2p") {
      runtime.set_memory_path(MemoryPath::P2P);
    } else if (memory_path == "xrt-host") {
      runtime.set_memory_path(MemoryPath::XrtHost);
    } else {
      std::cerr << "unknown --memory-path=" << memory_path
                << " (want p2p or xrt-host)\n";
      return 2;
    }
    std::cerr << "csd_agent: cache policy=" << cache_policy
              << " memory_path=" << memory_path << "\n";
    std::cerr << "csd_agent: real_image_topk FPGA="
              << (runtime.topk_ready() ? "ready" : "disabled") << "\n";
    if (runtime.file_sum_ready()) {
      std::cerr << "csd_agent: file_sum64 args=" << runtime.kernel_arg_count()
                << " ("
                << (runtime.kernel_arg_count() == kKernelArgsV2
                        ? "v2: aligned window supported, O_DIRECT used for needle payloads"
                        : "v1: legacy payload-aligned reads only, no O_DIRECT for needles")
                << ")\n";
    } else {
      std::cerr << "csd_agent: file_sum64 disabled; top-k uses aligned window\n";
    }
    const int listen_fd = create_listener(listen);
    std::cerr << "csd_agent ready on " << listen << "\n";
    for (;;) {
      const int client_fd = ::accept(listen_fd, nullptr, nullptr);
      if (client_fd < 0) continue;
      handle_client(client_fd, runtime);
    }
  } catch (const std::exception& e) {
    std::cerr << "csd_agent fatal: " << e.what() << "\n";
    return 1;
  }
  return 0;
}
