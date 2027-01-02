"""Known lines about the server's caches."""

from __future__ import annotations

from llm.providers.omlx_server_log.fields import Shape, shapes

CACHE_SHAPES: list[Shape] = [
    *shapes(
        "cache.paged_ssd_cache",
        ("PagedSSDCacheManager initialized: dir={folder:folder}, max_size={max:size}"
         "⟨, hot_cache={hot:size}⟩, auto_size={auto:bool}, existing_files={files:n}"
         "⟨, disk_free={free:size}, cache_used={used:size}, incompatible_files={other:int}⟩",
         "Cache started: folder {folder}, max size {max}⟨, hot cache {hot}⟩, auto size {auto}, "
         "files {files}⟨, disk free {free}, cache used {used}, incompatible files {other}⟩"),
        ("SSD cache scan complete: scanned={scanned:n}, indexed={indexed:n}, errors={errors:n}, "
         "total_size={total:size}, gdn_sidecars={sidecars:n}"
         "⟨, skipped_incompatible={skipped:n} blocks ({skipped_size:size})⟩"
         "⟨, skipped_gdn_sidecars={skipped_sidecars:n}⟩⟨, gdn_size={gdn:size}⟩"
         "⟨, removed_torn_tmp={torn:n}⟩"
         "⟨, unreadable_orphans={orphans:n} (left on disk; not indexed or budgeted)⟩",
         "Cache scan complete: scanned {scanned}, indexed {indexed}, errors {errors}, "
         "total size {total}, sidecars {sidecars}⟨, skipped incompatible {skipped} ({skipped_size})⟩"
         "⟨, skipped sidecars {skipped_sidecars}⟩⟨, sidecar size {gdn}⟩⟨, removed torn files {torn}⟩"
         "⟨, unreadable files {orphans}⟩"),
        ("SSD cache startup cleanup: evicted={files:n}, freed={freed:size}, remaining={left:size}, "
         "limit={limit:size}",
         "Cache startup cleanup: evicted {files}, freed {freed}, remaining {left}, limit {limit}"),
        ("SSD cache file missing: {file:file}", "Cache file missing: {file}"),
        ("Failed to load block from SSD cache: {err:error}", "Cache block load failed: {err}"),
        ("Failed to read {file:file}: {err:error}", "Cache file read failed: {file}; {err}"),
        ("SSD cache disk full, cannot write block {block:hex} via {src:source}: {err:error} "
         "(subsequent saves will recompute disk pressure)",
         "Cache disk full: block {block} not written ({src}); {err}"),
        ("SSD cache {src:source} write failed for {block:hex}: {err:error}",
         "Cache write failed: block {block} ({src}); {err}"),
        ("SSD write queue saturated (cap={cap:n}); writing evicted block {block:hex} inline",
         "Cache write queue full (cap {cap}): evicted block {block} written inline"),
        ("SSD cache write queue saturated (cap={cap:n}); writing {block:hex} inline",
         "Cache write queue full (cap {cap}): block {block} written inline"),
        ("Failed to check disk usage for SSD cache dir {where:rest}",
         "Cache disk usage check failed; error text left out"),
        ("SSD cache disk pressure: effective limit {limit:size} (configured {configured:size}), "
         "disk nearly full",
         "Cache disk pressure: effective limit {limit}, configured {configured}, disk nearly full"),
        ("SSD cache is full of the chain being stored ({used:size} used, limit {limit:size} of "
         "{configured:size} configured): not storing the rest of it",
         "Cache full of the chain being stored: {used} used, limit {limit} of {configured}; "
         "rest not stored"),
        ("SSD cache did not store a block: block {block:hex} of its chain is not cached",
         "Cache block not stored: block {block} of its chain is not cached"),
        ("Writer thread dead during hot cache clear, dropping {count:n} remaining entries unflushed",
         "Cache writer thread stopped during hot cache clear: {count} entries not flushed"),
        ("Writer thread died during shutdown flush, aborting ({done:n} flushed, {left:int} remaining)",
         "Cache writer thread stopped during shutdown flush: {done} flushed, {left} remaining"),
        ("SSD cache writer thread did not stop within {seconds:num}s",
         "Cache writer thread did not stop within {seconds}s"),
        ("Failed to flush {count:n} hot cache blocks", "Cache failed to flush {count} hot cache blocks"),
        ("Flushed {count:n} hot cache blocks to SSD", "Cache flushed {count} hot cache blocks"),
        ("Hot cache promotion failed for block {block:hex}: {err:error} "
         "({total:n} promotion failures total)",
         "Cache hot promotion failed: block {block}; {err}; {total} failures total"),
        ("SSD cache evicted {files:n} files to stay within {limit:size}",
         "Cache evicted {files} files to stay within {limit}"),
        ("SSD cache size enforcement: freed {freed:size}, evicted {files:n} files",
         "Cache size enforcement: freed {freed}, evicted {files} files"),
        ("Failed to delete evicted SSD cache file {where:rest}",
         "Cache failed to delete an evicted file; error text left out"),
        ("Failed to delete SSD cache file: {err:error}", "Cache file delete failed: {err}"),
        ("Failed to remove corrupted SSD cache file {where:rest}",
         "Cache failed to remove a corrupted file; error text left out"),
        ("Failed to prepare block for SSD cache: {err:error}", "Cache block prepare failed: {err}"),
        ("Preload failed for block {block:hex}: {err:error}",
         "Cache preload failed: block {block}; {err}"),
        ("Preloaded {done:n}/{of:n} blocks into hot cache (time={ms:num}ms)",
         "Cache preloaded {done}/{of} blocks into hot cache in {ms}ms"),
        ("Cleared {count:n} hot cache entries ({flushed:n} flushed to SSD first)",
         "Cache cleared {count} hot cache entries, {flushed} flushed first"),
        ("Cleared SSD cache: deleted {count:n} files", "Cache cleared: deleted {count} files"),
        ("Shrank hot-cache-only tier by {freed:size}; evicted chains are not persisted to SSD",
         "Cache hot-only tier shrunk by {freed}; evicted chains not persisted"),
        ("Shrank hot cache by {freed:size}", "Cache hot cache shrunk by {freed}"),
        ("Corrupt layer_cache_types metadata JSON in cache file {where:rest}",
         "Cache file has corrupt layer type metadata; block unusable"),
        ("Corrupt layer_meta_states metadata JSON in cache file {where:rest}",
         "Cache file has corrupt layer state metadata; block unusable"),
        ("Replacing incompatible indexed cache block {block:hex}: {why:rest}",
         "Cache replacing an incompatible indexed block {block}"),
        ("Replacing incompatible hot cache block {block:hex}: {why:rest}",
         "Cache replacing an incompatible hot block {block}"),
    ),
    *shapes(
        "cache.boundary_snapshot_store",
        ("Boundary snapshot write queue full, writing snapshot {what:word}/{tokens:n} inline",
         "Boundary snapshot write queue full: snapshot of {tokens} tokens written inline"),
        ("Inline boundary snapshot write failed for {what:word}/{tokens:n}: {err:error}",
         "Boundary snapshot write failed at {tokens} tokens: {err}"),
        ("Refusing to load unsafe boundary snapshot path: {where:rest}",
         "Boundary snapshot not loaded: unsafe path"),
        ("Failed to reset boundary snapshot {where:rest}",
         "Boundary snapshot reset failed; error text left out"),
    ),
    *shapes(
        "cache.vision_feature_cache",
        ("Vision cache disk full: {err:error}", "Vision cache disk full: {err}"),
        ("Vision cache background write failed: {err:error}", "Vision cache write failed: {err}"),
        ("Failed to load vision features from {where:rest}",
         "Vision cache read failed; error text left out"),
        ("Failed to remove unusable vision cache file {where:rest}",
         "Vision cache failed to remove an unusable file; error text left out"),
        ("Failed to remove evicted vision cache file {where:rest}",
         "Vision cache failed to remove an evicted file; error text left out"),
        ("Failed to clean up vision cache file {where:rest}",
         "Vision cache failed to clean up a file; error text left out"),
    ),
    *shapes(
        "cache.prefix_cache",
        ("Failed to reconstruct cache: {err:error}", "Prefix cache reconstruction failed: {err}"),
        ("Failed to save block {block:n} to tiered cache", "Prefix cache failed to save block {block}"),
        ("Layer {layer:n}: failed to reconstruct {what:rest}",
         "Prefix cache layer {layer} reconstruction failed"),
        ("CacheList layer {layer:n}: reconstruction failed",
         "Prefix cache layer {layer} reconstruction failed"),
        ("TQ layer {layer:n}: reconstruction failed: {err:error}",
         "Prefix cache layer {layer} reconstruction failed: {err}"),
        ("Incomplete cache reconstruction: got {got:n} layers, expected {want:n}",
         "Prefix cache reconstruction incomplete: {got} of {want} layers"),
        ("Cannot reconstruct cache: MLX not available",
         "Prefix cache cannot reconstruct: MLX not available"),
        ("Cannot reconstruct cache: PagedSSDCacheManager not configured",
         "Prefix cache cannot reconstruct: disk cache not configured"),
    ),
]
