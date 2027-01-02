#pragma once
#include "ppu_recomp.h"
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <vector>

namespace mlb16_rtts_equip {

inline bool enabled() {
    static const bool on = [] {
        const char* s = getenv("MLB16_RTTS_UNLOCK_EQUIPMENT");
        return !(s && strcmp(s, "0") == 0);
    }();
    return on;
}

inline bool debug_enabled() {
    static const bool on = [] {
        const char* s = getenv("MLB16_RTTS_EQUIPMENT_DEBUG");
        return s && strcmp(s, "1") == 0;
    }();
    return on;
}

constexpr uint32_t kInventoryManagerGlobal = 0x0114DC60u;
constexpr uint32_t kRttsEquipmentViewVtable = 0x01033A70u;
constexpr uint32_t kItemTypeEquipment = 2u;
constexpr uint32_t kMaxInventoryItems = 4096u;

inline bool is_rtts_equipment_view(uint32_t view_addr) {
    return view_addr >= 0x00010000u && vm_read32(view_addr) == kRttsEquipmentViewVtable;
}

inline bool inventory_is_empty(uint32_t inv) {
    if (inv < 0x00010000u)
        return true;

    const uint32_t items_begin = vm_read32(inv + 4u);
    const uint32_t items_end = vm_read32(inv + 8u);
    const uint32_t slots_begin = vm_read32(inv + 0x34u);
    const uint32_t slots_end = vm_read32(inv + 0x38u);
    return items_begin < 0x00010000u || items_end <= items_begin ||
           slots_begin < 0x00010000u || slots_end <= slots_begin;
}

inline void fallback_if_empty_cache(ppu_context* ctx) {
    if (!ctx || (int32_t)ctx->gpr[3] == 0)
        return;

    if (inventory_is_empty((uint32_t)ctx->gpr[31])) {
        fprintf(stderr,
                "[rtts-equip] cached INV file is empty; falling back to FRONTEND\\item_data_client.xml\n");
        ctx->gpr[3] = 0;
    }
}

inline bool skip_empty_save(ppu_context* ctx) {
    if (!ctx)
        return false;

    if (inventory_is_empty((uint32_t)ctx->gpr[3])) {
        if (debug_enabled()) {
            fprintf(stderr,
                    "[rtts-equip] skipping SaveInventory for empty CInventoryManager\n");
        }
        ctx->gpr[3] = 0;
        return true;
    }
    return false;
}

// Temporarily sets quantity=1 on all unowned equipment items (type_id=2) inside
// CInventoryManager for the duration of RTTS equipment UI building, equipping,
// and load validation, then restores their original quantity=0 on exit/restore
// so Diamond Dynasty inventory and INV_%s caches are never modified.
class UnlockScope {
public:
    UnlockScope() = default;

    explicit UnlockScope(ppu_context* ctx, const char* tag) {
        if (enabled() && ctx && is_rtts_equipment_view((uint32_t)ctx->gpr[3]))
            activate(tag);
    }

    void activate(const char* tag) {
        if (!enabled() || active_)
            return;

        const uint32_t inv = vm_read32(kInventoryManagerGlobal);
        if (inv < 0x00010000u)
            return;

        const uint32_t begin = vm_read32(inv + 4u);
        const uint32_t end = vm_read32(inv + 8u);
        if (begin < 0x00010000u || end <= begin || ((end - begin) & 3u) != 0u)
            return;

        uint32_t count = (end - begin) / 4u;
        if (count > kMaxInventoryItems)
            count = kMaxInventoryItems;

        if (boosted_.capacity() < count)
            boosted_.reserve(count);

        for (uint32_t i = 0; i < count; ++i) {
            const uint32_t item = vm_read32(begin + i * 4u);
            if (item < 0x00010000u)
                continue;
            if (vm_read32(item + 8u) == kItemTypeEquipment && vm_read32(item + 0xCu) == 0u) {
                vm_write32(item + 0xCu, 1u);
                boosted_.push_back(item);
            }
        }

        active_ = true;
        tag_ = tag;

        if (debug_enabled()) {
            fprintf(stderr,
                    "[rtts-equip] %s: temporarily unlocked %zu/%u equipment items\n",
                    tag_ ? tag_ : "?", boosted_.size(), count);
        }
    }

    void restore() {
        if (!active_)
            return;

        for (uint32_t item : boosted_)
            vm_write32(item + 0xCu, 0u);

        if (debug_enabled()) {
            fprintf(stderr,
                    "[rtts-equip] %s: restored %zu equipment items\n",
                    tag_ ? tag_ : "?", boosted_.size());
        }

        boosted_.clear();
        active_ = false;
    }

    ~UnlockScope() {
        restore();
    }

    UnlockScope(const UnlockScope&) = delete;
    UnlockScope& operator=(const UnlockScope&) = delete;
    UnlockScope(UnlockScope&&) = delete;
    UnlockScope& operator=(UnlockScope&&) = delete;

private:
    std::vector<uint32_t> boosted_;
    const char* tag_ = nullptr;
    bool active_ = false;
};

} // namespace mlb16_rtts_equip
