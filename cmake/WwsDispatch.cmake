set(spu_channels "${PS3RECOMP_DIR}/runtime/spu/spu_channels.c")
set_property(DIRECTORY APPEND PROPERTY CMAKE_CONFIGURE_DEPENDS "${spu_channels}")
file(READ "${spu_channels}" channels_source)

# The SDK normally checks signatures after an indirect branch only for its
# LittleBigPlanet image 2. MLB's byte-identical WWS policy is image 1. Its
# streamed job modules are lifted at LS 0x4000, as recorded by lift_jobmods.py.
set(original [=[    spu_fn fn = spu_lifted_lookup(ctx, ctx->pc);]=])
set(replacement [=[
    // A DMA list can replace the job without updating the resident image.
    // Recheck the header at job entry before looking up any cached function.
    spu_fn wws_job_fn = NULL;
    if (ctx->image_id == 1 && ctx->policy_mode && ctx->pc >= 0x4000 && ctx->pc < 0x3E000) {
        const uint8_t* job = ctx->ls + 0x4000;
        const uint32_t entry = (uint32_t)job[0x10] << 24 | (uint32_t)job[0x11] << 16 |
                               (uint32_t)job[0x12] << 8 | job[0x13];
        if (ctx->pc - 0x4000u == entry) {
            const int image = spu_overlay_match_sig(job);
            if (ctx->resident_ovl != image) {
                ctx->resident_ovl = image;
                spu_dcache_residency_changed(ctx);
            }
        }
        // A direct DMA can also have installed a shorter verified region.
        if (ctx->resident_ovl) wws_job_fn = spu_lookup(ctx->pc, ctx->resident_ovl);
    }
    spu_fn fn = wws_job_fn ? wws_job_fn : spu_lifted_lookup(ctx, ctx->pc);
]=])
string(FIND "${channels_source}" "${original}" wws_dispatch_offset)
if(wws_dispatch_offset LESS 0)
    message(FATAL_ERROR "The ps3recomp WWS dispatch block differs from the version expected by MLB16Recomp.")
endif()
string(REPLACE "${original}" "${replacement}" channels_source "${channels_source}")
set(patched_channels "${CMAKE_CURRENT_BINARY_DIR}/runtime/spu_channels.c")
file(CONFIGURE OUTPUT "${patched_channels}" CONTENT "${channels_source}" @ONLY)

get_target_property(runtime_sources ps3recomp_runtime SOURCES)
list(FILTER runtime_sources EXCLUDE REGEX "/runtime/spu/spu_channels[.]c$")
set_property(TARGET ps3recomp_runtime PROPERTY SOURCES "${runtime_sources}")
target_sources(ps3recomp_runtime PRIVATE "${patched_channels}")
