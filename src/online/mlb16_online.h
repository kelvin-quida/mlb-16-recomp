#pragma once

/*
 * MLB 16: The Show (BCUS01089) -- local online / Diamond Dynasty HLE bridge.
 *
 * Opt-in via MLB16_LOCAL_SERVER=1 (or --online CLI flag in main.cpp).
 * When disabled, registers nothing so offline behavior is completely unchanged.
 *
 * Environment variables:
 *   MLB16_LOCAL_SERVER=1        Enable loopback online mode
 *   MLB16_SERVER_HOST=127.0.0.1 Target host for redirected cellHttp requests
 *   MLB16_SERVER_PORT=10218     Target TCP port for redirected cellHttp requests
 *   MLB16_ONLINE_TRACE=1        Verbose logging of HTTP/NP calls
 *   PS3_NP_ONLINE_ID=PS3Player  Local PSN online ID (max 16 chars)
 */

#ifdef __cplusplus
extern "C" {
#endif

int  mlb16_online_is_enabled(void);
void mlb16_online_ensure_local_server(const char* data_dir);
void mlb16_online_register_hle(void);

#ifdef __cplusplus
}
#endif
