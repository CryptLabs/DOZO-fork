#pragma once
#include <chrono>
#include <filesystem>
#include <sys/file.h>

// A request from any reader renews the product. Finite diagnostic captures always
// generate their full evidence, independently of the workstation's live viewers.
inline bool camera_product_requested(const std::filesystem::path& directory, const char* name) {
    std::error_code error;
    const auto stamp = std::filesystem::last_write_time(directory / name, error);
    if (error) return false;
    const auto age = std::filesystem::file_time_type::clock::now() - stamp;
    return age >= decltype(age)::zero() && age < std::chrono::seconds(8);
}

// SSH snapshot readers can have read-only access to the capture directory.
// Their shared lock ends automatically, including when a reader is killed.
inline bool camera_snapshot_reader(int fd) {
    if (fd < 0) return false;
    if (::flock(fd, LOCK_EX | LOCK_NB) < 0) return true;
    ::flock(fd, LOCK_UN);
    return false;
}

// The first cloud, one as soon as somebody asks for it and then every fifteenth publication while it is wanted.
// A new snapshot reader gets its own even while a viewer keeps the cloud wanted: with a low publish_fps the next
// fifteenth publication comes after the reader has given up.
inline bool camera_cloud_due(unsigned long long published, bool wanted, bool was_wanted, bool reader, bool had_reader) {
    return published == 1 || (wanted && (!was_wanted || (reader && !had_reader) || published % 15 == 1));
}
