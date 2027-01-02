"""A model server's log comes back only as known lines, rebuilt from fixed words and checked values.

``zebrafish`` is a made-up marker: it stands wherever a line carries words that are
not a checked value, and no answer may hold it.
"""

from __future__ import annotations

import json
import os
import re
import time
from datetime import datetime, timedelta, timezone

import pytest

from infra.otel_logs import store as log_store
from llm.providers import omlx_process
from llm.providers.omlx_server_log import Known, LogQuery, read_server_log, reader
from llm.providers.omlx_server_log.shapes import SHAPES, rebuild
from llm.providers.omlx_spawn_settings import recorded_settings

MARK = "zebrafish"
MODEL, OTHER_MODEL = "Tiny-4bit", "Small-8bit"
FOLDER = "/var/example/cache"
KNOWN = Known(models=frozenset({MODEL, OTHER_MODEL}), cache_folder=FOLDER)
HEX = "0123456789abcdef"
BLOCK = bytes.fromhex(HEX * 4)
FILE = f"/tmp/{MARK}/0/{HEX * 4}.safetensors"
ERR = f"[Errno 28] No space left: '/tmp/{MARK}'"
E28 = "[Errno 28] ENOSPC"
HIDDEN = "error text left out"

P, B, V, X = (f"omlx.cache.{n}" for n in (
    "paged_ssd_cache", "boundary_snapshot_store", "vision_feature_cache", "prefix_cache"))
S, M, C, H, L = (f"omlx.{n}" for n in (
    "server", "process_memory_enforcer", "engine_core", "scheduler", "engine_pool"))
PF, BF, VF, XF = (f"cache/{n}.py" for n in (
    "paged_ssd_cache", "boundary_snapshot_store", "vision_feature_cache", "prefix_cache"))
SF, MF, CF, HF, LF = (f"{n}.py" for n in (
    "server", "process_memory_enforcer", "engine_core", "scheduler", "engine_pool"))

#: (source file:line, logger, the source's own format string, its values, the exact record)
CASES = [
    (f"{PF}:2161", P, "PagedSSDCacheManager initialized: dir=%s, max_size=%s%s, auto_size=%s, existing_files=%s%s",
     (FOLDER, "10.00 GB", ", hot_cache=1.00 GB", True, 3,
      ", disk_free=5.00 GB, cache_used=12 B, incompatible_files=0"),
     f"Cache started: folder {FOLDER}, max size 10.00 GB, hot cache 1.00 GB, auto size True, files 3, "
     "disk free 5.00 GB, cache used 12 B, incompatible files 0"),
    (f"{PF}:2161", P, "PagedSSDCacheManager initialized: dir=%s, max_size=%s%s, auto_size=%s, existing_files=%s%s",
     (f"/tmp/{MARK}", "10.00 GB", "", False, 0, ""),
     "Cache started: folder [folder left out], max size 10.00 GB, auto size False, files 0"),
    # Built in parts at cache/paged_ssd_cache.py:2675-2696.
    (f"{PF}:2696", P, "SSD cache scan complete: scanned=%d, indexed=%d, errors=%d, total_size=%s, gdn_sidecars=%d",
     (9, 8, 1, "2.00 MB", 0),
     "Cache scan complete: scanned 9, indexed 8, errors 1, total size 2.00 MB, sidecars 0"),
    (f"{PF}:2696", P,
     "SSD cache scan complete: scanned=%d, indexed=%d, errors=%d, total_size=%s, gdn_sidecars=%d, "
     "skipped_incompatible=%d blocks (%s), skipped_gdn_sidecars=%d, gdn_size=%s, removed_torn_tmp=%d, "
     "unreadable_orphans=%d (left on disk; not indexed or budgeted)",
     (9, 8, 1, "2.00 MB", 2, 3, "1.00 KB", 4, "5 B", 6, 7),
     "Cache scan complete: scanned 9, indexed 8, errors 1, total size 2.00 MB, sidecars 2, skipped "
     "incompatible 3 (1.00 KB), skipped sidecars 4, sidecar size 5 B, removed torn files 6, unreadable "
     "files 7"),
    (f"{PF}:2704", P, "SSD cache startup cleanup: evicted=%d, freed=%s, remaining=%s, limit=%s",
     (4, "1.00 GB", "9.00 GB", "10.00 GB"),
     "Cache startup cleanup: evicted 4, freed 1.00 GB, remaining 9.00 GB, limit 10.00 GB"),
    (f"{PF}:4457", P, "SSD cache file missing: %s", (FILE,), f"Cache file missing: block {HEX}"),
    (f"{PF}:4659", P, "SSD cache file missing: %s", (f"/tmp/{MARK}",), "Cache file missing: [file left out]"),
    (f"{PF}:4527", P, "Failed to load block from SSD cache: %s", (f"[load_safetensors] Failed to open file {MARK}",),
     "Cache block load failed: [load_safetensors] Failed to open"),
    (f"{PF}:2660", P, "Failed to read %s: %s", (FILE, f"[read] Unable to read {MARK}"),
     f"Cache file read failed: block {HEX}; [read] Unable to read"),
    (f"{PF}:3510", P,
     "SSD cache disk full, cannot write block %s via %s: %s (subsequent saves will recompute disk pressure)",
     (HEX, "background", ERR), f"Cache disk full: block {HEX} not written (background); {E28}"),
    (f"{PF}:3527", P, "SSD cache %s write failed for %s: %s", ("inline-fallback", HEX, MARK),
     f"Cache write failed: block {HEX} (inline-fallback); {HIDDEN}"),
    (f"{PF}:2325", P, "SSD write queue saturated (cap=%s); writing evicted block %s inline", (16, HEX),
     f"Cache write queue full (cap 16): evicted block {HEX} written inline"),
    (f"{PF}:4127", P, "SSD cache write queue saturated (cap=%s); writing %s inline", (16, HEX),
     f"Cache write queue full (cap 16): block {HEX} written inline"),
    (f"{PF}:5289", P, "Failed to check disk usage for SSD cache dir %s: %s", (f"/tmp/{MARK}", ERR),
     "Cache disk usage check failed; error text left out"),
    (f"{PF}:5380", P, "SSD cache disk pressure: effective limit %s (configured %s), disk nearly full",
     ("1.00 GB", "100.00 GB"), "Cache disk pressure: effective limit 1.00 GB, configured 100.00 GB, disk nearly full"),
    (f"{PF}:5436", P,
     "SSD cache is full of the chain being stored (%s used, limit %s of %s configured): not storing the rest of it",
     ("9.00 GB", "9.50 GB", "10.00 GB"),
     "Cache full of the chain being stored: 9.00 GB used, limit 9.50 GB of 10.00 GB; rest not stored"),
    (f"{PF}:5461", P, "SSD cache did not store a block: block %s of its chain is not cached", (HEX,),
     f"Cache block not stored: block {HEX} of its chain is not cached"),
    (f"{PF}:5575", P, "Writer thread dead during hot cache clear, dropping %s remaining entries unflushed", (3,),
     "Cache writer thread stopped during hot cache clear: 3 entries not flushed"),
    (f"{PF}:5883", P, "Writer thread died during shutdown flush, aborting (%s flushed, %s remaining)", (2, 5),
     "Cache writer thread stopped during shutdown flush: 2 flushed, 5 remaining"),
    (f"{PF}:5920", P, "SSD cache writer thread did not stop within %ss", (30.0,),
     "Cache writer thread did not stop within 30.0s"),
    (f"{PF}:5900", P, "Failed to flush %s hot cache blocks", (2,), "Cache failed to flush 2 hot cache blocks"),
    (f"{PF}:5898", P, "Flushed %s hot cache blocks to SSD", (2,), "Cache flushed 2 hot cache blocks"),
    (f"{PF}:2439", P, "Hot cache promotion failed for block %s: %s (%d promotion failures total)", (HEX, MARK, 4),
     f"Cache hot promotion failed: block {HEX}; {HIDDEN}; 4 failures total"),
    (f"{PF}:5421", P, "SSD cache evicted %d files to stay within %s", (7, "10.00 GB"),
     "Cache evicted 7 files to stay within 10.00 GB"),
    (f"{PF}:5511", P, "SSD cache size enforcement: freed %s, evicted %s files", ("1.00 GB", 7),
     "Cache size enforcement: freed 1.00 GB, evicted 7 files"),
    (f"{PF}:5547", P, "Failed to delete evicted SSD cache file %s: %s", (FILE, MARK),
     "Cache failed to delete an evicted file; error text left out"),
    (f"{PF}:5255", P, "Failed to delete SSD cache file: %s", (ERR,), f"Cache file delete failed: {E28}"),
    (f"{PF}:4534", P, "Failed to remove corrupted SSD cache file %s: %s", (FILE, MARK),
     "Cache failed to remove a corrupted file; error text left out"),
    (f"{PF}:4148", P, "Failed to prepare block for SSD cache: %s", (f"[write] Unable to write {MARK}",),
     "Cache block prepare failed: [write] Unable to write"),
    (f"{PF}:4980", P, "Preload failed for block %s: %s", (HEX, f"[load] Failed to open {MARK}"),
     f"Cache preload failed: block {HEX}; [load] Failed to open"),
    (f"{PF}:5000", P, "Preloaded %s/%s blocks into hot cache (time=%.1fms)", (3, 4, 12.5),
     "Cache preloaded 3/4 blocks into hot cache in 12.5ms"),
    (f"{PF}:5585", P, "Cleared %d hot cache entries (%d flushed to SSD first)", (5, 4),
     "Cache cleared 5 hot cache entries, 4 flushed first"),
    (f"{PF}:5689", P, "Cleared SSD cache: deleted %s files", (5,), "Cache cleared: deleted 5 files"),
    (f"{PF}:5631", P, "Shrank hot-cache-only tier by %s; evicted chains are not persisted to SSD", ("1.00 GB",),
     "Cache hot-only tier shrunk by 1.00 GB; evicted chains not persisted"),
    (f"{PF}:5637", P, "Shrank hot cache by %s", ("1.00 GB",), "Cache hot cache shrunk by 1.00 GB"),
    (f"{PF}:3396", P,
     "Corrupt layer_cache_types metadata JSON in cache file %s; treating the block as unusable.", (FILE,),
     "Cache file has corrupt layer type metadata; block unusable"),
    (f"{PF}:3408", P,
     "Corrupt layer_meta_states metadata JSON in cache file %s; treating the block as unusable.", (FILE,),
     "Cache file has corrupt layer state metadata; block unusable"),
    (f"{PF}:3757", P, "Replacing incompatible indexed cache block %s: %s", (HEX, MARK),
     f"Cache replacing an incompatible indexed block {HEX}"),
    (f"{PF}:3779", P, "Replacing incompatible hot cache block %s: %s", (HEX, MARK),
     f"Cache replacing an incompatible hot block {HEX}"),
    (f"{BF}:383", B, "Boundary snapshot write queue full, writing snapshot %s/%d inline", (MARK, 512),
     "Boundary snapshot write queue full: snapshot of 512 tokens written inline"),
    (f"{BF}:1047", B, "Inline boundary snapshot write failed for %s/%d: %s", (MARK, 512, ERR),
     f"Boundary snapshot write failed at 512 tokens: {E28}"),
    (f"{BF}:419", B, "Refusing to load unsafe boundary snapshot path: %s", (FILE,),
     "Boundary snapshot not loaded: unsafe path"),
    (f"{BF}:135", B, "Failed to reset boundary snapshot %s: %s", (FILE, MARK),
     "Boundary snapshot reset failed; error text left out"),
    (f"{VF}:596", V, "Vision cache disk full: %s", (ERR,), f"Vision cache disk full: {E28}"),
    (f"{VF}:598", V, "Vision cache background write failed: %s", (MARK,), f"Vision cache write failed: {HIDDEN}"),
    (f"{VF}:472", V, "Failed to load vision features from %s: %s", (FILE, MARK),
     "Vision cache read failed; error text left out"),
    (f"{VF}:483", V, "Failed to remove unusable vision cache file %s: %s", (FILE, MARK),
     "Vision cache failed to remove an unusable file; error text left out"),
    (f"{VF}:413", V, "Failed to remove evicted vision cache file %s: %s", (FILE, MARK),
     "Vision cache failed to remove an evicted file; error text left out"),
    (f"{VF}:611", V, "Failed to clean up vision cache file %s: %s", (FILE, MARK),
     "Vision cache failed to clean up a file; error text left out"),
    (f"{XF}:5057", X, "Failed to reconstruct cache: %s", (MARK,), f"Prefix cache reconstruction failed: {HIDDEN}"),
    (f"{XF}:1728", X, "Failed to save block %s to tiered cache", (12,), "Prefix cache failed to save block 12"),
    (f"{XF}:4842", X, "Layer %s: failed to reconstruct %s", (2, MARK), "Prefix cache layer 2 reconstruction failed"),
    (f"{XF}:4586", X, "CacheList layer %s: reconstruction failed", (2,),
     "Prefix cache layer 2 reconstruction failed"),
    (f"{XF}:4784", X, "TQ layer %s: reconstruction failed: %s", (2, MARK),
     f"Prefix cache layer 2 reconstruction failed: {HIDDEN}"),
    (f"{XF}:5014", X, "Incomplete cache reconstruction: got %s layers, expected %s", (3, 4),
     "Prefix cache reconstruction incomplete: 3 of 4 layers"),
    (f"{XF}:3434", X, "Cannot reconstruct cache: MLX not available", (),
     "Prefix cache cannot reconstruct: MLX not available"),
    (f"{XF}:3438", X, "Cannot reconstruct cache: PagedSSDCacheManager not configured", (),
     "Prefix cache cannot reconstruct: disk cache not configured"),
    (f"{SF}:1062", S, "%s %s \u2192 %d: %s", ("POST", "/v1/chat/completions", 422, MARK),
     "Request refused or failed: POST /v1/chat/completions -> 422"),
    (f"{SF}:1120", S, "%s %s -> 400: %s", ("POST", "/v1/messages", MARK),
     "Request refused or failed: POST /v1/messages -> 400"),
    (f"{SF}:1303", S, "%s %s \u2192 %d (unhandled): %s", ("GET", f"/{MARK}", 500, MARK),
     "Request refused or failed: GET other path -> 500 (unhandled)"),
    (f"{SF}:5715", S,
     "Chat completion: model=%s, %s tokens in %.2fs (%s), prompt: %s, finish_reason=%s, max_tokens=%s, "
     "request_max_tokens=%s", (MODEL, 120, 4.5, "26.7 tok/s", 900, "stop", 4096, None),
     f"Chat completion: model {MODEL}, 120 tokens in 4.50s, 26.7 tok/s, prompt tokens 900, finish reason "
     "stop, max_tokens 4096, request_max_tokens None"),
    # The speed text of server.py:2401-2427, with every part it can have.
    (f"{SF}:5715", S,
     "Chat completion: model=%s, %s tokens in %.2fs (%s), prompt: %s, finish_reason=%s, max_tokens=%s, "
     "request_max_tokens=%s",
     (MODEL, 120, 4.5, "26.7 tok/s e2e, output=30.0 tok/s, canvas=40.0 tok/s, prompt=50.0 tok/s, "
      "work=60.0 tok/s, steps=8", 900, "length", None, 64),
     f"Chat completion: model {MODEL}, 120 tokens in 4.50s, 26.7 tok/s e2e, output 30.0 tok/s, canvas "
     "40.0 tok/s, prompt speed 50.0 tok/s, work 60.0 tok/s, steps 8, prompt tokens 900, finish reason "
     "length, max_tokens None, request_max_tokens 64"),
    (f"{SF}:7709", S,
     "Chat completion: model=%s, %s tokens in %.2fs (%s), prompt: %s, finish_reason=%s, max_tokens=%s, "
     "request_max_tokens=%s, stream_model_ttft=%s, stream_visible_ttft=%s",
     (MODEL, 1, 0.5, "2.0 tok/s", 9, "tool_calls", 8, 8, "0.25s", "unavailable"),
     f"Chat completion: model {MODEL}, 1 tokens in 0.50s, 2.0 tok/s, prompt tokens 9, finish reason "
     "tool_calls, max_tokens 8, request_max_tokens 8, first token 0.25s, first visible token unavailable"),
    (f"{SF}:5088", S, "Completion: model=%s, %s tokens in %.2fs (%.1f tok/s), prompt: %s",
     (MODEL, 120, 4.5, 26.7, 900),
     f"Completion: model {MODEL}, 120 tokens in 4.50s, 26.7 tok/s, prompt tokens 900"),
    (f"{SF}:8227", S, "Anthropic message: model=%s, %s tokens in %.2fs (%.1f tok/s)", (MODEL, 120, 4.5, 26.7),
     f"Anthropic message: model {MODEL}, 120 tokens in 4.50s, 26.7 tok/s"),
    (f"{SF}:9505", S, "Responses API: model=%s, %s tokens in %.2fs (%.1f tok/s)", (MODEL, 120, 4.5, 26.7),
     f"Responses API: model {MODEL}, 120 tokens in 4.50s, 26.7 tok/s"),
    # server.py:1205 and :1207, with the two names passed at server.py:6630 and :7346.
    (f"{SF}:1205", S, "%s prefill rejected: %s", ("chat streaming", MARK),
     "Chat streaming refused: prefill memory limit"),
    (f"{SF}:1205", S, "%s prefill rejected: %s", ("completion streaming", MARK),
     "Completion streaming refused: prefill memory limit"),
    (f"{SF}:1207", S, "Error during %s: %s", ("chat streaming", MARK), f"Chat streaming failed: {HIDDEN}"),
    (f"{SF}:1207", S, "Error during %s: %s", ("completion streaming", ERR), f"Completion streaming failed: {E28}"),
    (f"{SF}:3366", S, "SSE generator prefill rejected: %s", (MARK,), "Streaming refused: prefill memory limit"),
    (f"{SF}:3483", S, "JSON keepalive prefill rejected: %s", (MARK,), "Request refused: prefill memory limit"),
    (f"{SF}:3573", S, "JSON keepalive prefill rejected (fast path): %s", (MARK,),
     "Request refused: prefill memory limit"),
    (f"{SF}:7966", S, "Anthropic streaming prefill rejected: %s", (MARK,),
     "Anthropic streaming refused: prefill memory limit"),
    (f"{SF}:10020", S, "Responses API streaming prefill rejected: %s", (MARK,),
     "Responses streaming refused: prefill memory limit"),
    (f"{SF}:7971", S, "Error during Anthropic streaming: %s", (MARK,), f"Anthropic streaming failed: {HIDDEN}"),
    (f"{SF}:10027", S, "Error during Responses API streaming: %s", (MARK,),
     f"Responses streaming failed: {HIDDEN}"),
    (f"{SF}:3369", S, "SSE generator error: %s", (MARK,), f"Streaming failed: {HIDDEN}"),
    (f"{SF}:3487", S, "JSON keepalive request aborted: %s", (MARK,), "Request aborted"),
    (f"{SF}:3492", S, "JSON keepalive request failed (%d): %s", (503, MARK), "Request failed with status 503"),
    (f"{MF}:1817", M, "Memory pressure level: %s -> %s (current=%s, soft=%s, hard=%s, ceiling=%s)",
     ("ok", "hard", "9.0GB", "7.0GB", "8.0GB", "10.0GB"),
     "Memory pressure ok -> hard: current 9.0GB, soft 7.0GB, hard 8.0GB, ceiling 10.0GB"),
    (f"{MF}:1877", M, "Memory pressure after hot-cache shrink: %s -> %s (current=%s, freed_hot=%s)",
     ("hard", "soft", "7.5GB", "1.0GB"),
     "Memory pressure after hot cache shrink hard -> soft: current 7.5GB, freed 1.0GB"),
    (f"{MF}:2082", M, "Memory pressure post-eviction: %s -> %s (current=%s)", ("hard", "ok", "5.0GB"),
     "Memory pressure after eviction hard -> ok: current 5.0GB"),
    (f"{MF}:1840", M,
     "%s memory pressure: deferring enforcement (poll %d/%d) while pooled Metal buffers drain on %d "
     "scheduler(s)", ("Hard", 1, 3, 2), "Memory pressure Hard: enforcement deferred (poll 1/3) on 2 schedulers"),
    (f"{MF}:574", M, "Memory guard tier changed: %s -> %s", ("safe", "custom"), "Memory guard tier safe -> custom"),
    (f"{MF}:594", M, "Memory guard custom ceiling changed: %s -> %s", ("8.0GB", "9.0GB"),
     "Memory guard custom ceiling 8.0GB -> 9.0GB"),
    (f"{MF}:758", M, "Memory guard could not read available memory; using static ceiling fallback: %s", (MARK,),
     f"Memory guard could not read available memory; static ceiling used; {HIDDEN}"),
    (f"{MF}:1090", M, "Memory guard: kernel Metal cap changed at runtime, %s -> %s", ("8.0GB", "9.0GB"),
     "Memory guard: kernel Metal cap 8.0GB -> 9.0GB"),
    (f"{MF}:1317", M, "Shrank shared hot cache under memory pressure: freed=%s target_hot=%s protected=%d",
     ("1.0GB", "2.0GB", 4),
     "Memory pressure shrank the shared hot cache: freed 1.0GB, target 2.0GB, protected 4"),
    (f"{MF}:1353", M, "Shrank hot cache under memory pressure: freed=%s protected=%d", ("1.0GB", 4),
     "Memory pressure shrank the hot cache: freed 1.0GB, protected 4"),
    (f"{MF}:1408", M, "Pressure cache reclaim request failed: %s", (MARK,), f"Memory cache reclaim failed: {HIDDEN}"),
    (f"{MF}:1413", M, "Requested pressure cache reclaim on %d scheduler(s) (%spool=%s)",
     (2, "freed_hot=1.0GB, ", "3.0GB"),
     "Memory cache reclaim requested on 2 schedulers, freed hot 1.0GB, pool 3.0GB"),
    (f"{MF}:1413", M, "Requested pressure cache reclaim on %d scheduler(s) (%spool=%s)", (2, "", "3.0GB"),
     "Memory cache reclaim requested on 2 schedulers, pool 3.0GB"),
    (f"{MF}:1439", M, "Prefill memory guard: %s", ("disabled",), "Prefill memory guard disabled"),
    (f"{MF}:1451", M, "Memory requeue request failed: %s", (MARK,), f"Memory requeue failed: {HIDDEN}"),
    (f"{MF}:1627", M, "Emergency memory abort failed for '%s': %s", (MARK, MARK),
     "Memory emergency abort failed; error text left out"),
    (f"{MF}:1698", M, "Process memory enforcer error: %s", (MARK,), f"Memory enforcer error: {HIDDEN}"),
    (f"{MF}:1927", M, "Aborted %s requests on '%s' before eviction", (2, MODEL),
     f"Memory eviction: stopped 2 requests on {MODEL} first"),
    (f"{MF}:1931", M, "Evicting model '%s' (pressure=%s)", (MODEL, "soft"),
     f"Memory eviction of model {MODEL} (pressure soft)"),
    (f"{MF}:1950", M, "Hard memory pressure: keeping %d request(s) on '%s' queued instead of aborting", (2, MODEL),
     f"Hard memory pressure: kept 2 requests on {MODEL} queued"),
    (f"{MF}:1965", M, "Hard memory pressure: aborted %d request(s) on '%s' and kept model loaded", (2, MODEL),
     f"Hard memory pressure: stopped 2 requests on {MODEL}, model kept"),
    (f"{MF}:1989", M, "Hard memory pressure: requested abort/unload for '%s' (aborted=%d)", (MODEL, 2),
     f"Hard memory pressure: asked to unload {MODEL}, stopped 2"),
    (f"{MF}:2001", M, "Aborting in-progress load of '%s' (hard memory pressure)", (MODEL,),
     f"Hard memory pressure: stopped loading {MODEL}"),
    (f"{MF}:2022", M,
     "Emergency memory pressure: aborted %d in-flight request(s) (current=%s, ceiling=%s); models kept loaded.",
     (2, "9.9GB", "10.0GB"),
     "Emergency memory pressure: stopped 2 requests, current 9.9GB, ceiling 10.0GB; models kept"),
    (f"{MF}:2048", M,
     "Hard memory pressure, no evictable models and no loads in progress: requested idle reclaim on %d "
     "scheduler(s).", (2,), "Hard memory pressure, nothing to evict: idle reclaim on 2 schedulers"),
    (f"{MF}:2055", M, "Hard memory pressure but no models loaded.", (), "Hard memory pressure with no models loaded"),
    (f"{CF}:1133", C, "Aborted %s requests due to memory pressure", (2,), "Memory pressure: stopped 2 requests"),
    (f"{CF}:1137", C, "Aborted %d requests: %s", (2, MARK), "Stopped 2 requests"),
    (f"{HF}:5786", H,
     "[guard:%s] context too large at progress=%d kv_len=%d: %.2fGB + min-chunk transient exceeds prefill "
     "safety cap %.2fGB (%d%% of effective ceiling %.2fGB)", (MARK, 1, 2, 3.0, 4.0, 90, 5.0),
     "Memory guard: context too large at progress 1, kv_len 2: 3.00GB, cap 4.00GB (90% of ceiling 5.00GB)"),
    (f"{HF}:5815", H,
     "[guard:%s] admission terms: current=%.2fGB predicted_transient=%.2fGB observed_max_bytes=%.2fGB "
     "ane_prefill_transient_bytes=%.2fGB", (MARK, 1.0, 2.0, 3.0, 0.0),
     "Memory guard admission: current 1.00GB, predicted 2.00GB, observed max 3.00GB, ANE 0.00GB"),
    (f"{HF}:6559", H, "Memory admission stalled for %s: %s", (MARK, MARK), "Memory admission stalled for a request"),
    (f"{HF}:6615", H, "Store-cache admission stalled for %s: %s (in_flight=%d pending_cleanups=%d cap=%d)",
     (MARK, MARK, 1, 2, 3),
     "Memory admission for cache store stalled: in flight 1, pending cleanups 2, cap 3"),
    (f"{HF}:5327", H, "Prefill interrupted at %s/%s tokens: %s request(s) aborted", (10, 20, 1),
     "Prefill stopped at 10/20 tokens: 1 requests stopped"),
    (f"{HF}:14112", H, "Preflight rejected (%d tokens, cached=%d, request_id=%s): %s", (10, 2, MARK, MARK),
     "Memory guard refused a request: 10 tokens, 2 cached"),
    (f"{HF}:14134", H, "Preflight safety-cap rejected (%d tokens, cached=%d, request_id=%s): %s",
     (10, 2, MARK, MARK), "Memory guard safety cap refused a request: 10 tokens, 2 cached"),
    (f"{HF}:14474", H,
     "Request %s rejected by prefill memory guard before its cached prefix was restored: %s", (MARK, MARK),
     "Memory guard refused a request before restoring its cached prefix"),
    (f"{HF}:14632", H, "Request %s rejected by prefill memory guard: %s", (MARK, MARK),
     "Memory guard refused a request"),
    (f"{HF}:8744", H, "Chunked prefill capacity rejected for %s: %s", (MARK, MARK),
     "Prefill capacity refused a request"),
    (f"{HF}:14934", H, "Chunked prefill (first chunk) capacity rejected for %s: %s", (MARK, MARK),
     "Prefill capacity refused a request"),
    (f"{HF}:15016", H, "Prefill capacity rejected for %s: %s", (MARK, MARK), "Prefill capacity refused a request"),
    (f"{HF}:8750", H, "Chunked prefill failed for %s: %s", (MARK, MARK),
     "Request failed in prefill; error text left out"),
    (f"{HF}:14956", H, "Chunked prefill (first chunk) failed for %s: %s", (MARK, MARK),
     "Request failed in prefill; error text left out"),
    (f"{HF}:15040", H, "Prefill failed for %s: %s", (MARK, MARK), "Request failed in prefill; error text left out"),
    (f"{LF}:4500", L, "Loading model: %s", (MODEL,), f"Loading model {MODEL}"),
    (f"{LF}:4498", L, "Loading model as LM (force_lm=True): %s", (MODEL,), f"Loading model {MODEL} as LM"),
    (f"{LF}:5060", L, "Loaded model: %s (actual: %s, local estimate: %s, full model: %s, total: %s)",
     (MODEL, "2.00GB", "2.10GB", "2.20GB", "4.00GB"),
     f"Loaded model {MODEL}: actual 2.00GB, local estimate 2.10GB, full 2.20GB, total 4.00GB"),
    (f"{LF}:4786", L, "Successfully loaded %s as VLM (fallback from force_lm)", (MODEL,), f"Loaded model {MODEL} as VLM"),
    (f"{LF}:4825", L, "Successfully loaded %s as LLM (fallback from VLM)", (MODEL,), f"Loaded model {MODEL} as LLM"),
    (f"{LF}:5152", L, "Preloading pinned model: %s", (MODEL,), f"Loading pinned model {MODEL}"),
    (f"{LF}:5155", L, "Failed to preload pinned model %s: %s", (MODEL, MARK),
     f"Load of pinned model {MODEL} failed: {HIDDEN}"),
    (f"{LF}:5103", L, "Model load failed for '%s'; caching failure until next discovery refresh", (MODEL,),
     f"Load of model {MODEL} failed"),
    (f"{LF}:5089", L, "Model load for '%s' ran out of Metal memory", (MODEL,),
     f"Load of model {MODEL} ran out of Metal memory"),
    (f"{LF}:4838", L, "Model load aborted by memory enforcer: %s", (MODEL,),
     f"Load of model {MODEL} stopped by the memory guard"),
    (f"{LF}:4792", L, "VLM loading failed for %s, falling back to LLM: %s", (MODEL, MARK),
     f"Load of model {MODEL} as VLM failed, trying LLM: {HIDDEN}"),
    (f"{LF}:4755", L, "LM loading failed for VLM model %s (force_lm=True), falling back to VLM engine: %s",
     (MODEL, ERR), f"Load of model {MODEL} as LM failed, trying VLM: {E28}"),
    (f"{LF}:2136", L, "Skipping load retry for '%s' after cached failure: %s", (MODEL, MARK),
     f"Load of model {MODEL} skipped after an earlier failure"),
    (f"{LF}:4132", L, "Unloading model: %s (immediate abort)", (MODEL,), f"Unloading model {MODEL}"),
    (f"{LF}:3143", L, "Unloading VLM engine for %s (force_lm=True, reloading as LM)", (MODEL,),
     f"Unloading model {MODEL} to reload as LM"),
    (f"{LF}:2815", L, "Unloading pending model '%s' after activity drained (%s)", (MODEL, MARK),
     f"Unloading pending model {MODEL}"),
    (f"{LF}:4318", L, "Unloaded model: %s, freed=%s (expected>=%s), active_memory: %s (settled)",
     (MODEL, "2.00GB", "1.90GB", "0.50GB"),
     f"Unloaded model {MODEL}: freed 2.00GB, expected 1.90GB, active 0.50GB"),
    (f"{LF}:4219", L, "Unloaded %s model: %s, released its process (%s planned)", ("Splash", MODEL, "2.00GB"),
     f"Unloaded Splash model {MODEL}: 2.00GB planned"),
    (f"{LF}:3549", L, "Single model mode: unloading '%s' for '%s'", (MODEL, OTHER_MODEL),
     f"Single model mode: unloading {MODEL} for {OTHER_MODEL}"),
    (f"{LF}:5324", L, "TTL expired for model '%s' (idle %.0fs > ttl %ss)", (MODEL, 61.0, 60),
     f"Model {MODEL} idle 61s, past its 60s TTL"),
    (f"{LF}:3261", L, "Evicting '%s' to fit '%s' under the admission soft target (%s > %s)",
     (MODEL, OTHER_MODEL, "9.00GB", "8.00GB"),
     f"Memory eviction of {MODEL} to fit {OTHER_MODEL}: 9.00GB over 8.00GB"),
    (f"{LF}:3771", L, "Evicting idle model '%s' for prefill headroom on '%s' (request=%s, projected=%s > target=%s)",
     (MODEL, OTHER_MODEL, MARK, "9.00GB", "8.00GB"),
     f"Memory eviction of idle {MODEL} for prefill on {OTHER_MODEL}: 9.00GB over 8.00GB"),
    (f"{LF}:3825", L, "Released %s of hot cache for prefill request %s on '%s'", ("1.00GB", MARK, MODEL),
     f"Memory: released 1.00GB of hot cache for prefill on {MODEL}"),
    (f"{HF}:8737", H, "Paused chunked prefill request %s for LRU eviction (reason=%s)", (MARK, MARK),
     "Request paused in prefill to evict a model"),
    (f"{HF}:16876", H, "Paused request %s for prefill LRU eviction (reason=%s)", (MARK, MARK),
     "Request paused to evict a model"),
    (f"{HF}:16482", H, "Prefill for %s exhausted %d memory-pressure retries; failing with a clean error.",
     (MARK, 3), "Request failed after 3 memory-pressure retries"),
    (f"{HF}:16494", H, "Requeued %s for prefill retry %d/%d after memory pressure.", (MARK, 1, 3),
     "Request queued again after memory pressure, retry 1 of 3"),
    (f"{HF}:16668", H, "Memory pressure: requeued %d request(s) in %.1fs; tokens kept in the SSD cache: %s",
     (2, 1.5, MARK), "Memory pressure: 2 requests queued again in 1.5s"),
    (f"{HF}:18236", H, "Evicted %s blocks permanently (~%s estimated)", (4, "1.50 GB"),
     "Evicted 4 blocks permanently, about 1.50 GB"),
    (f"{HF}:18290", H, "Evicted %s blocks from index (data preserved on paged SSD, ~%s metadata freed)",
     (4, "2.00 MB"), "Evicted 4 blocks from the index, kept on disk, about 2.00 MB freed"),
]


@pytest.mark.parametrize("source,logger,fmt,values,expected", CASES, ids=[c[0] for c in CASES])
def test_each_known_line_gives_exactly_its_record(source, logger, fmt, values, expected):
    assert rebuild(logger, fmt % values if values else fmt, KNOWN) == expected
    assert MARK not in expected


def test_every_shape_has_a_case():
    covered = set()
    for _source, logger, fmt, values, _expected in CASES:
        message = fmt % values if values else fmt
        covered.add(next(i for i, s in enumerate(SHAPES)
                         if s.logger == logger and s.rebuild(message, KNOWN) is not None))
    assert covered == set(range(len(SHAPES)))
    # No field was left as literal text by a mistyped kind.
    assert not any(re.search(r"\\\{[a-z_0-9]+:", s.pattern.pattern) for s in SHAPES)


def test_a_line_of_one_logger_is_not_taken_from_another():
    assert rebuild(M, "Shrank hot cache by 1.00 GB", KNOWN) is None


@pytest.mark.parametrize("filler", ["a", "a/", ", ", " ", "0", "a: ", ": ", "' for '", ", 1 tokens in ", "/0.safetensors"])
def test_a_very_long_message_is_judged_quickly(filler):
    prefixes = {(s.logger, s.pattern.pattern.split("(?P<")[0].replace("\\", "")) for s in SHAPES}
    body = filler * (1_000_000 // len(filler))
    slowest = 0.0
    for logger, prefix in prefixes:
        started = time.perf_counter()
        rebuild(logger, prefix + body, KNOWN)
        slowest = max(slowest, time.perf_counter() - started)
    assert slowest < 1


# --- the files ------------------------------------------------------------------

BASE = datetime(2026, 6, 15, 12, 0, 0)  # the file's local time
START = BASE.astimezone(timezone.utc)
GOOD = "Shrank hot cache by %d B"


def stamp(seconds: float) -> str:
    moment = START + timedelta(seconds=seconds)
    return moment.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def line(seconds: float, message: str, logger: str = P, level: str = "WARNING") -> str:
    local = BASE + timedelta(seconds=seconds)
    return (f"{local:%Y-%m-%d %H:%M:%S},{local.microsecond // 1000:03d} - {logger} - {level} - [-] - "
            f"{message}\n")


def write(folder, *lines: str, name: str = "server.log"):
    (folder / name).write_bytes("".join(lines).encode("utf-8", "surrogateescape"))


def answer(folder, *, since=-60.0, until=3600.0, min_level="WARNING", limit=30, logger=None,
           contains=None) -> str:
    query = LogQuery(START + timedelta(seconds=since), START + timedelta(seconds=until),
                     min_level, limit, logger, contains)
    return read_server_log(folder, query, KNOWN, started_with=None, window=[], max_bytes=16 * 1024)


def read(folder, **kwargs) -> dict:
    return json.loads(answer(folder, **kwargs))


def sizes(result: dict) -> list[int]:
    return [int(r["message"].split()[-2]) for r in result["records"]]


def test_lines_that_are_not_known_are_only_counted(tmp_path):
    write(tmp_path,
          line(1, f"{MARK} {MARK}", S),
          line(2, GOOD % 7)[len("2026-06-15 "):],  # no date: not a header
          f"  {MARK}\n",
          f"Traceback {MARK}\n",
          line(3, f"{MARK}", "omlx.server", "INFO"),
          line(4, f"{MARK}", S, "DEBUG"),
          line(5, GOOD % 1, P, "Level 5"))
    result = read(tmp_path, min_level="INFO")
    assert result["records"] == []
    assert result["left_out"] == {"WARNING": 1, "other": 5, "INFO": 1}
    assert MARK not in answer(tmp_path, min_level="INFO")


def test_each_line_of_the_file_is_read_on_its_own(tmp_path):
    forged = line(2, "POST /v1/models \u2192 404: " + MARK, S)
    write(tmp_path, line(1, f"{MARK}\n{forged.rstrip()}", S))
    result = read(tmp_path)
    assert [r["message"] for r in result["records"]] == ["Request refused or failed: POST /v1/models -> 404"]
    assert MARK not in answer(tmp_path)


@pytest.mark.parametrize("route,status", [
    ("/v1/chat/completions", 200), ("/v1/chat/completions", 422), ("/v1/chat/completions", 404),
    ("/v1/messages", 400), ("/v1/models", 401), ("/admin/api/login", 401), ("/admin/api/login", 422),
])
def test_a_request_record_is_its_method_path_and_status(tmp_path, route, status):
    tail = f"{MARK * 400} {MARK}"
    write(tmp_path, line(1, f"POST {route} \u2192 {status}: {tail}", S))
    assert [r["message"] for r in read(tmp_path)["records"]] == [
        f"Request refused or failed: POST {route} -> {status}"]
    assert MARK not in answer(tmp_path)


@pytest.mark.parametrize("error,written", [
    (f"{MARK}", HIDDEN),
    (f"{MARK} [Errno 2] {MARK}", HIDDEN),
    (f"[Errno 2] {MARK}", "[Errno 2] ENOENT"),
    (f"[Errno 2] [read] Unable to read {MARK}", "[Errno 2] ENOENT"),
    (f"[Errno 9999] {MARK}", HIDDEN),
    (f"[save_safetensors] Failed to open {MARK}", "[save_safetensors] Failed to open"),
    (f"{MARK} [load] Failed to open", HIDDEN),
])
def test_error_text_gives_only_a_number_or_a_listed_start(error, written):
    assert rebuild(P, f"Failed to load block from SSD cache: {error}", KNOWN) == (
        f"Cache block load failed: {written}")


@pytest.mark.parametrize("separator", ["\u2028", "\u0085", "\r", "\x0b", "\x0c", "\x1c"])
def test_only_a_newline_ends_a_line(tmp_path, separator):
    inner = line(2, GOOD % 2).rstrip()
    write(tmp_path, line(1, f"{MARK}{separator}{inner}{separator}{MARK}", S),
          line(3, f"POST /v1/models \u2192 404: {MARK}{separator}{inner}", S))
    result = read(tmp_path)
    assert len(result["records"]) == 1 and result["left_out"] == {"WARNING": 1}
    assert MARK not in answer(tmp_path)


def test_what_is_not_on_a_list_is_replaced_or_counted(tmp_path):
    chat = ("Chat completion: model=%s, 1 tokens in 1.00s (1.0 tok/s), prompt: 1, finish_reason=%s, "
            "max_tokens=1, request_max_tokens=1")
    write(tmp_path,
          line(1, chat % (MARK, MARK), S),
          line(2, f"POST /v1/{MARK} \u2192 404: x", S),
          line(3, "POST /v1/models \u2192 499: x", S),
          line(4, f"{MARK} /v1/models \u2192 404: x", S),
          line(5, GOOD % 1, f"omlx.{MARK}"),
          line(6, GOOD % 1, P, MARK))
    result = read(tmp_path, min_level="INFO")
    assert [r["message"] for r in result["records"]] == [
        "Request refused or failed: POST /v1/models -> other status",
        "Request refused or failed: POST other path -> 404",
        "Chat completion: model [name left out], 1 tokens in 1.00s, 1.0 tok/s, prompt tokens 1, "
        "finish reason other, max_tokens 1, request_max_tokens 1",
    ]
    assert result["left_out"] == {"WARNING": 2, "other": 1}
    assert MARK not in answer(tmp_path, min_level="INFO")


@pytest.mark.parametrize("arrow", ["->", "\u2192"])
@pytest.mark.parametrize("before", ["", "x: ", "Error: 'x ", "GET ", "GET x ", "GET /a b "])
def test_a_request_line_needs_a_whole_path_and_a_known_status(tmp_path, before, arrow):
    write(tmp_path, line(1, f"{before}{arrow} 1000000001: x", S), line(2, f"{before}{arrow} 9021: x", S))
    result = read(tmp_path)
    assert result["records"] == [] and result["left_out"] == {"WARNING": 2}


def test_a_left_out_part_before_a_written_value_is_one_word():
    for shape in SHAPES:
        kinds = list(shape.kinds.values())
        for at, kind in enumerate(kinds):
            if kind == "drop":
                assert set(kinds[at + 1:]) <= {"drop", "rest"}, shape.template


@pytest.mark.parametrize("by", ["contains", "logger"])
def test_a_search_says_nothing_about_lines_that_are_not_shown(tmp_path, by):
    write(tmp_path, line(1, f"{MARK} {MARK}", S), line(2, f"POST /{MARK} \u2192 404: {MARK}", S),
          line(3, f"Failed to load block from SSD cache: {MARK}"))
    absent = "x" * len(MARK)
    assert answer(tmp_path, **{by: MARK}) == answer(tmp_path, **{by: absent})


def test_filters_run_on_the_rebuilt_record(tmp_path):
    write(tmp_path, line(1, GOOD % 1), line(2, "Loading model: " + MODEL, L))
    assert sizes(read(tmp_path, contains="HOT CACHE")) == [1]
    assert len(read(tmp_path, logger="omlx.cache")["records"]) == 1
    assert len(read(tmp_path, logger="omlx")["records"]) == 2


NO_MATCH = ("{} lines at this level are in this window, but none match contains or logger. "
            "Call again without them to see the lines.")
LOWER = ("No matching lines at {} or above, but {} lower-level lines are in this window; "
         "call again with min_level=INFO to see them.")
UNSHOWN = ("{} lines in this window are of a kind this tool doesn't show. "
           "That is not the same as nothing happening.")
TIMED_OUT = ("The read ran out of time at {0}, so older lines weren't looked at. "
             "Call again with until={0}.")
STARTS = "This server's log starts at {}; nothing older is kept."


def test_a_search_that_matches_none_of_the_known_lines_says_how_many_there_are(tmp_path):
    write(tmp_path, line(1, GOOD % 1), line(2, GOOD % 2), line(3, GOOD % 3, level="INFO"),
          line(4, MARK, S))
    result = read(tmp_path, since=1, contains="absent")
    assert result["note"] == NO_MATCH.format(2)
    assert result["below_min_level"] == 1
    assert answer(tmp_path, since=1, contains="absent") == answer(tmp_path, since=1, contains=MARK)
    assert answer(tmp_path, since=1, logger="absent") == answer(tmp_path, since=1, logger=S + MARK)


def test_counts_do_not_depend_on_the_filters(tmp_path):
    write(tmp_path, line(1, GOOD % 1), line(2, GOOD % 2, level="INFO"), line(3, MARK, S, "ERROR"))
    for kwargs in ({}, {"contains": "hot"}, {"logger": "absent"}, {"limit": 1}):
        result = read(tmp_path, **kwargs)
        assert (result["left_out"], result["below_min_level"]) == ({"ERROR": 1}, 1)
    assert read(tmp_path, min_level="ERROR")["left_out"] == {"ERROR": 1}


def test_an_empty_answer_names_the_lower_level_lines(tmp_path):
    write(tmp_path, line(1, GOOD % 1, level="INFO"), line(2, MARK, S))
    assert read(tmp_path, since=1, min_level="ERROR")["note"] == LOWER.format("ERROR", 1)


def test_an_empty_answer_counts_lines_of_other_kinds(tmp_path):
    write(tmp_path, line(1, MARK, S), line(2, MARK, S))
    assert read(tmp_path, since=1)["note"] == UNSHOWN.format(2)


@pytest.mark.parametrize("since,with_records", [(-60, True), (-60, False), (-7200, False)])
def test_a_window_older_than_the_log_says_where_it_starts(tmp_path, since, with_records):
    write(tmp_path, line(0, GOOD % 1))
    result = read(tmp_path, since=since, until=60 if with_records else -30)
    assert bool(result["records"]) is with_records
    assert result["note"] == STARTS.format(stamp(0))


def test_the_window_includes_since_and_not_until(tmp_path):
    write(tmp_path, *(line(i, GOOD % i) for i in range(5)))
    assert sizes(read(tmp_path, since=1, until=3)) == [2, 1]


def test_paging_by_until_loses_and_repeats_nothing(tmp_path):
    times = [1, 2, 2, 2, 3, 4, 4, 5, 6, 6, 6, 7]
    write(tmp_path, *(line(t, GOOD % i) for i, t in enumerate(times)))
    seen, until = [], 3600.0
    for _ in range(12):
        result = read(tmp_path, until=until, limit=4, since=0)
        seen += sizes(result)
        if not result["more_matching"]:
            break
        moment = result["records"][-1]["time"]
        assert f"until={moment}," in result["note"]
        until = (datetime.fromisoformat(moment.replace("Z", "+00:00")) - START).total_seconds()
    assert sorted(seen) == list(range(len(times))) and len(seen) == len(times)


def test_an_answer_stays_under_its_size_and_says_how_to_go_on(tmp_path):
    long = ("Memory pressure level: ok -> hard (current=%d.0GB, soft=100000.0GB, hard=100000.0GB, "
            "ceiling=100000.0GB)")
    write(tmp_path, *(line(i, long % i, M) for i in range(200)))
    text = answer(tmp_path, limit=100)
    result = json.loads(text)
    assert len(text.encode()) <= 16 * 1024 and result["truncated_for_size"]
    assert f"until={result['records'][-1]['time']}," in result["note"]
    assert result["records"][0]["time"] == stamp(199)
    assert result["records"][-1]["time"] == stamp(200 - len(result["records"]))


def in_small_chunks(monkeypatch, size=400):
    monkeypatch.setattr(reader, "CHUNK_BYTES", size)


def test_out_of_time_it_returns_what_it_read_and_where_to_go_on(tmp_path, monkeypatch):
    write(tmp_path, line(1, GOOD % 1), line(2, GOOD % 2), line(3, GOOD % 3))
    monkeypatch.setattr(log_store, "READ_DEADLINE_SECONDS", -1)
    seen, until = [], 3600.0
    for _ in range(5):
        result = read(tmp_path, since=1, until=until)
        seen += sizes(result)
        if "ran out of time" not in result.get("note", ""):
            break
        assert result["note"] == TIMED_OUT.format(result["records"][-1]["time"])
        until = (datetime.fromisoformat(result["records"][-1]["time"].replace("Z", "+00:00"))
                 - START).total_seconds()
    assert seen == [3, 2, 1]


def test_out_of_time_with_cut_records_names_the_oldest_shown(tmp_path, monkeypatch):
    write(tmp_path, line(0, MARK, S), *(line(i, GOOD % i) for i in range(1, 9)))
    monkeypatch.setattr(log_store, "READ_DEADLINE_SECONDS", 0.05)
    # Time runs out once five moments have been read.
    ticks = iter([0.0, 0.0, 0.0, 0.0, 0.0])
    monkeypatch.setattr(reader.time, "monotonic", lambda: next(ticks, 9.0))
    result = read(tmp_path, limit=2)
    assert sizes(result) == [8, 7] and result["more_matching"]
    assert "ran out of time" not in result["note"]
    assert " Counts cover only the part of this window that was read." in result["note"]
    assert result["left_out"] == {}  # the oldest line was never reached
    assert f"until={stamp(7)}," in result["note"]


def test_the_time_note_comes_before_the_empty_answer_note(tmp_path, monkeypatch):
    write(tmp_path, line(1, GOOD % 1), line(2, GOOD % 2), line(3, GOOD % 3))
    monkeypatch.setattr(log_store, "READ_DEADLINE_SECONDS", -1)
    result = read(tmp_path, contains="absent")
    assert result["note"].startswith(f"{TIMED_OUT.format(stamp(3))} {NO_MATCH.format(1)}")
    assert "lower-level" not in result["note"]


def test_newest_first_across_a_rotated_file(tmp_path):
    write(tmp_path, line(1, GOOD % 1), line(2, GOOD % 2), name="server.log.2026-06-15")
    write(tmp_path, line(86400, GOOD % 3), f"{MARK}\n")
    assert sizes(read(tmp_path, until=90000)) == [3, 2, 1]
    assert read(tmp_path, until=90000)["left_out"] == {"other": 1}


def test_only_the_named_files_are_read(tmp_path):
    for name in ("server.log.bak", "server.log.2026-06-15.gz", "other.log"):
        write(tmp_path, line(1, GOOD % 9), name=name)
    write(tmp_path, line(1, GOOD % 1))
    assert sizes(read(tmp_path)) == [1]


def test_a_symlinked_log_is_not_followed(tmp_path):
    write(tmp_path, line(1, GOOD % 9), name="elsewhere")
    (tmp_path / "server.log").symlink_to(tmp_path / "elsewhere")
    (tmp_path / "server.log.2026-06-14").symlink_to(tmp_path / "elsewhere")
    os.mkfifo(tmp_path / "server.log.2026-06-13")
    result = read(tmp_path)
    assert result["records"] == []
    assert result["note"] == (
        "These are there but couldn't be opened, so their lines aren't here: "
        "server.log, server.log.2026-06-14, server.log.2026-06-13.")


def test_a_log_that_cannot_be_opened_is_named(tmp_path, monkeypatch):
    write(tmp_path, line(1, GOOD % 1), name="server.log.2026-06-15")
    write(tmp_path, line(86400, GOOD % 2))
    whole = os.open

    def refuse_current(path, *args, **kwargs):
        if str(path).endswith("server.log"):
            raise PermissionError(13, "no")
        return whole(path, *args, **kwargs)

    monkeypatch.setattr(reader.os, "open", refuse_current)
    result = read(tmp_path, until=90000)
    assert sizes(result) == [1]
    assert result["note"] == "These are there but couldn't be opened, so their lines aren't here: server.log."


WENT_BACK = ("This computer's clock went back at 2026-11-01T09:00:00.000Z: lines written just after "
             "that show a time that is too early, and lines near it can be missing.")


@pytest.fixture
def autumn(monkeypatch):
    monkeypatch.setenv("TZ", "America/Los_Angeles")
    time.tzset()
    yield
    monkeypatch.undo()
    time.tzset()


@pytest.mark.parametrize("since,until,noted", [
    ((1, 9), (1, 10), True), ((1, 8), (1, 9), True), ((1, 0), (1, 20), True),
    ((1, 13), (1, 14), False), ((1, 4), (1, 5), False), ((2, 9), (2, 10), False),
])
def test_a_window_near_the_clock_going_back_says_so(tmp_path, autumn, since, until, noted):
    write(tmp_path, "2026-10-31 12:00:00,000 - " + P + " - WARNING - [-] - " + GOOD % 1 + "\n",
          "2026-11-02 12:00:00,000 - " + P + " - WARNING - [-] - " + GOOD % 2 + "\n")
    day = [datetime(2026, 11, d, h, tzinfo=timezone.utc) for d, h in (since, until)]
    result = json.loads(read_server_log(
        tmp_path, LogQuery(*day, "WARNING", 30), KNOWN, started_with=None, window=[], max_bytes=16384))
    assert (WENT_BACK in result.get("note", "")) is noted


def test_a_file_that_rotates_during_a_read_is_read_once(tmp_path, monkeypatch):
    write(tmp_path, line(1, GOOD % 1))
    listdir = os.listdir

    def rotate_then_list(folder):
        os.rename(tmp_path / "server.log", tmp_path / "server.log.2026-06-15")
        write(tmp_path, line(2, GOOD % 2))
        return listdir(folder)

    monkeypatch.setattr(reader.os, "listdir", rotate_then_list)
    assert sizes(read(tmp_path)) == [1]


@pytest.mark.parametrize("text", ["", "\n", "x", line(1, GOOD % 1).rstrip()])
def test_an_empty_or_unfinished_file_gives_no_record(tmp_path, text):
    write(tmp_path, text)
    assert read(tmp_path)["records"] == []


def test_no_log_yet(tmp_path):
    assert read(tmp_path / "none")["note"] == "this server has not written a log yet"


def test_invalid_utf8_does_not_raise(tmp_path):
    (tmp_path / "server.log").write_bytes(
        b"\xff\xfe\n" + line(1, "x").encode()[:-1] + b"\xff\n" + line(2, GOOD % 2).encode())
    assert sizes(read(tmp_path)) == [2]


@pytest.mark.parametrize("length", [300, 390, 400, 401, 799, 800, 801, 5000])
def test_lines_around_the_chunk_size(tmp_path, monkeypatch, length):
    in_small_chunks(monkeypatch)
    long = line(2, "x" * (length - len(line(2, "")) + 1), S, "ERROR")
    write(tmp_path, line(1, GOOD % 1), long, line(3, GOOD % 3))
    result = read(tmp_path)
    assert sizes(result) == [3, 1] and result["left_out"] == {"ERROR": 1}


def test_a_huge_line_is_counted_without_being_held(tmp_path):
    write(tmp_path, line(1, GOOD % 1), line(2, MARK * 3_400_000, S, "ERROR"), line(3, GOOD % 3))
    result = read(tmp_path)
    assert sizes(result) == [3, 1] and result["left_out"] == {"ERROR": 1}


@pytest.mark.parametrize("date", ["2020-01-01", "2199-01-01"])
def test_lines_with_dates_out_of_order_hide_no_line(tmp_path, monkeypatch, date):
    in_small_chunks(monkeypatch, 4096)
    inner = f"{date} 00:00:00,000 - {S} - WARNING - [-] - {MARK}\n"
    write(tmp_path, *(line(i, GOOD % i) for i in range(400)), line(400, "x", S), inner * 100,
          *(line(i, GOOD % i) for i in range(401, 500)))
    assert sizes(read(tmp_path, since=300, until=400, limit=100)) == list(range(399, 299, -1))
    assert MARK not in answer(tmp_path, since=300)


@pytest.mark.parametrize("hours", [2, 24, 120])
def test_one_later_date_hides_no_line(tmp_path, monkeypatch, hours):
    in_small_chunks(monkeypatch, 4096)
    write(tmp_path, *(line(i, GOOD % i) for i in range(200)),
          line(200 + hours * 3600, "x" * 3000, S), *(line(i, GOOD % i) for i in range(200, 400)))
    for log in tmp_path.iterdir():
        os.utime(log, (BASE.timestamp() + 400,) * 2)
    for since in range(0, 400, 50):
        assert sizes(read(tmp_path, since=since, until=since + 50, limit=100)) == list(
            range(since + 49, since - 1, -1))


def test_an_old_window_is_reached_without_reading_what_is_newer(tmp_path, monkeypatch):
    in_small_chunks(monkeypatch, 4096)
    write(tmp_path, *(line(i, GOOD % i) for i in range(2000)))
    ends = []
    whole = reader._lines_backwards
    monkeypatch.setattr(reader, "_lines_backwards", lambda fd, end: ends.append(end) or whole(fd, end))
    assert sizes(read(tmp_path, since=10, until=13)) == [12, 11, 10]
    assert ends[0] < (tmp_path / "server.log").stat().st_size / 20


# --- the spawn record -----------------------------------------------------------


def test_the_spawn_record_keeps_only_the_listed_settings(tmp_path):
    settings = {"log_level": "info", "paged_ssd_cache_dir": FOLDER, "api_key": MARK, "added": MARK,
                "model_dir": MARK, "hot_cache_max_size": None, "initial_cache_blocks": {"a": MARK}}
    omlx_process.write_pid(tmp_path, "seat", os.getpid(), started_with={**settings, "port": 8210})
    path = omlx_process.pid_path(tmp_path, "seat")
    assert recorded_settings(path) == {
        "port": 8210, "log_level": "info", "paged_ssd_cache_dir": FOLDER, "no_cache": False}
    assert MARK not in path.read_text()


def test_an_older_record_still_reads_and_keeps_the_field_when_rewritten(tmp_path):
    omlx_process.write_pid(tmp_path, "seat", os.getpid())
    path = omlx_process.pid_path(tmp_path, "seat")
    assert recorded_settings(path) is None and omlx_process.read_pid(tmp_path, "seat") == os.getpid()
    omlx_process.write_pid(tmp_path, "seat", os.getpid(), started_with={"port": 1})
    record = json.loads(path.read_text())
    record["create_time"], _ = record["create_time"], record.pop("started")
    path.write_text(json.dumps(record))
    assert omlx_process.read_pid(tmp_path, "seat") == os.getpid()
    assert "started" in json.loads(path.read_text())
    assert recorded_settings(path) == {"port": 1, "no_cache": True}
