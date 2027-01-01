#pragma once
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <atomic>

namespace mlb16_faces {
struct Test {
    int id;
    int limit;
};

inline Test settings() {
    static const Test test = [] {
        const char* s = getenv("MLB16_UMPIRE_TEST");
        if (s && strlen(s) == 3 && (s[0] == 'A' || s[0] == 'B') &&
            s[1] == '1' && s[2] >= '6' && s[2] <= '9')
            return Test{10 + s[2] - '0', s[0] == 'A' ? 16 : 20};
        return Test{-1, 20};
    }();
    return test;
}

inline uint64_t model(uint64_t original) {
    const auto test = settings();
    if (test.id < 0) return original;
    fprintf(stderr, "[umpire] model %llu -> %d, limit %d\n",
            (unsigned long long)original, test.id, test.limit);
    return test.id;
}

inline int limit(int id, int base) {
    const auto test = settings();
    if (test.id >= 0 && id == test.id) {
        static std::atomic<unsigned> seen{0};
        const unsigned bit = base == 29 ? 1 : 2;
        if (!(seen.fetch_or(bit) & bit))
            fprintf(stderr, "[umpire] ID %d %s: %s\n", id,
                    base == 29 ? "AO" : "color/normal",
                    id < test.limit ? "accepted" : "rejected");
    }
    return test.limit;
}
}
