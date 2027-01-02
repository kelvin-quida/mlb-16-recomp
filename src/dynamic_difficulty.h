#pragma once
#include "ppu_recomp.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>

namespace mlb16_dd {

inline bool enabled() {
    static const bool on = [] {
        const char* s = getenv("MLB16_DD_FIX");
        return !(s && strcmp(s, "0") == 0);
    }();
    return on;
}

inline bool debug_enabled() {
    static const bool on = [] {
        const char* s = getenv("MLB16_DD_DEBUG");
        return s && strcmp(s, "1") == 0;
    }();
    return on;
}

// BCUS01089 v01.00 advances team->0x58 (current batter index) inside
// func_002CE340 -> func_00B2B9F4 BEFORE emitting event 0xC9 (PA_END), which
// runs func_00B09768 (Dynamic Difficulty update). In RTTS / Player Lock, only
// one batter on the team is human, so func_00B0514C(1) sees the next (CPU)
// teammate and skips updating batting Dynamic Difficulty.
//
// func_00B2B9F4 preserves the batter who just finished in team->0x64 and sets
// team->0x3D = 1. Temporarily restore team->0x58 for the duration of
// func_00B09768 so Dynamic Difficulty evaluates the actual batter, then put
// team->0x58 back on exit.
class PrevBatterScope {
public:
    explicit PrevBatterScope(ppu_context* ctx)
        : dd_mgr_(ctx ? (uint32_t)ctx->gpr[3] : 0u),
          team_addr_(0u),
          saved_batter_idx_(0u),
          prev_batter_idx_(0u),
          prog_before_(0u),
          active_(false)
    {
        if (!enabled() || !ctx)
            return;

        const uint32_t game = vm_read32(0x01122DFCu);
        if (game < 0x00010000u)
            return;

        // RTTS / Player Lock active when game->0x34 >= 0.
        const int32_t locked_player = (int32_t)vm_read32(game + 0x34u);
        if (locked_player < 0)
            return;

        // Resolve batting team (matches func_002A5938).
        const uint32_t state = vm_read32(game + 0x8u);
        if (state < 0x00010000u)
            return;
        const uint32_t team_idx = (vm_read8(state + 0xCu) == 0) ? 1u : 0u;
        const uint32_t team = vm_read32(game + 4u + team_idx * 4u);
        if (team < 0x00010000u)
            return;

        // Only restore when func_00B2B9F4 just advanced the batter.
        if (vm_read8(team + 0x3Du) == 0)
            return;

        const uint32_t curr_idx = vm_read32(team + 0x58u);
        const uint32_t prev_idx = vm_read32(team + 0x64u);
        if (prev_idx == curr_idx || prev_idx >= 64u)
            return;

        const uint32_t roster = vm_read32(team + 0x8u);
        if (roster < 0x00010000u || vm_read32(roster + prev_idx * 4u) < 0x00010000u)
            return;

        team_addr_ = team;
        saved_batter_idx_ = curr_idx;
        prev_batter_idx_ = prev_idx;
        active_ = true;

        if (debug_enabled() && dd_mgr_ >= 0x00010000u)
            prog_before_ = vm_read32(dd_mgr_ + 0x299A0u);

        vm_write32(team + 0x58u, prev_idx);
    }

    ~PrevBatterScope() {
        if (!active_)
            return;

        vm_write32(team_addr_ + 0x58u, saved_batter_idx_);

        if (debug_enabled()) {
            const uint32_t prog_after = (dd_mgr_ >= 0x00010000u)
                ? vm_read32(dd_mgr_ + 0x299A0u)
                : 0u;
            fprintf(stderr,
                    "[dd] PA end: team=0x%08X batter 0x58=%u->%u (restored %u), prog_B %u->%u\n",
                    team_addr_, saved_batter_idx_, prev_batter_idx_,
                    saved_batter_idx_, prog_before_, prog_after);
        }
    }

    PrevBatterScope(const PrevBatterScope&) = delete;
    PrevBatterScope& operator=(const PrevBatterScope&) = delete;
    PrevBatterScope(PrevBatterScope&&) = delete;
    PrevBatterScope& operator=(PrevBatterScope&&) = delete;

private:
    uint32_t dd_mgr_;
    uint32_t team_addr_;
    uint32_t saved_batter_idx_;
    uint32_t prev_batter_idx_;
    uint32_t prog_before_;
    bool active_;
};

} // namespace mlb16_dd
