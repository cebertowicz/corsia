"""Known lines about requests, answers, memory and model loads."""

from __future__ import annotations

from llm.providers.omlx_server_log.fields import Shape, shapes

_ANSWER = (
    "model={model:model}, {tokens:n} tokens in {seconds:num}s ({speed:num} tok/s"
    "⟨{e2e:mark}⟩⟨, output={output:num} tok/s⟩⟨, canvas={canvas:num} tok/s⟩"
    "⟨, prompt={prompt_tps:num} tok/s⟩⟨, work={work:num} tok/s⟩⟨, steps={steps:n}⟩)"
)
_ANSWER_OUT = (
    "model {model}, {tokens} tokens in {seconds}s, {speed} tok/s⟨{e2e}⟩"
    "⟨, output {output} tok/s⟩⟨, canvas {canvas} tok/s⟩⟨, prompt speed {prompt_tps} tok/s⟩"
    "⟨, work {work} tok/s⟩⟨, steps {steps}⟩"
)
_CHAT = (
    "Chat completion: " + _ANSWER + ", prompt: {prompt:n}, finish_reason={finish:finish}, "
    "max_tokens={max:limit}, request_max_tokens={asked:limit}"
)
_CHAT_OUT = (
    "Chat completion: " + _ANSWER_OUT + ", prompt tokens {prompt}, finish reason {finish}, "
    "max_tokens {max}, request_max_tokens {asked}"
)
_REQUEST = "{method:method} {path:route} {arrow:arrow} {status:status}⟨{unhandled:unhandled}⟩: {detail:rest}"
_REQUEST_OUT = "Request refused or failed: {method} {path} -> {status}⟨{unhandled}⟩"

SERVER_SHAPES: list[Shape] = [
    *shapes(
        "server",
        (_REQUEST, _REQUEST_OUT),
        (_CHAT, _CHAT_OUT),
        (_CHAT + ", stream_model_ttft={model_ttft:ttft}, stream_visible_ttft={visible_ttft:ttft}",
         _CHAT_OUT + ", first token {model_ttft}, first visible token {visible_ttft}"),
        ("Completion: " + _ANSWER + ", prompt: {prompt:n}",
         "Completion: " + _ANSWER_OUT + ", prompt tokens {prompt}"),
        ("Anthropic message: " + _ANSWER, "Anthropic message: " + _ANSWER_OUT),
        ("Responses API: " + _ANSWER, "Responses API: " + _ANSWER_OUT),
        ("chat streaming prefill rejected: {why:rest}", "Chat streaming refused: prefill memory limit"),
        ("completion streaming prefill rejected: {why:rest}",
         "Completion streaming refused: prefill memory limit"),
        ("SSE generator prefill rejected: {why:rest}", "Streaming refused: prefill memory limit"),
        ("JSON keepalive prefill rejected: {why:rest}", "Request refused: prefill memory limit"),
        ("JSON keepalive prefill rejected (fast path): {why:rest}",
         "Request refused: prefill memory limit"),
        ("Anthropic streaming prefill rejected: {why:rest}",
         "Anthropic streaming refused: prefill memory limit"),
        ("Responses API streaming prefill rejected: {why:rest}",
         "Responses streaming refused: prefill memory limit"),
        ("Error during chat streaming: {err:error}", "Chat streaming failed: {err}"),
        ("Error during completion streaming: {err:error}", "Completion streaming failed: {err}"),
        ("Error during Anthropic streaming: {err:error}", "Anthropic streaming failed: {err}"),
        ("Error during Responses API streaming: {err:error}", "Responses streaming failed: {err}"),
        ("SSE generator error: {err:error}", "Streaming failed: {err}"),
        ("JSON keepalive request aborted: {why:rest}", "Request aborted"),
        ("JSON keepalive request failed ({status:status}): {why:rest}", "Request failed with status {status}"),
    ),
    *shapes(
        "process_memory_enforcer",
        ("Memory pressure level: {old:pressure} -> {new:pressure} (current={current:size}, "
         "soft={soft:size}, hard={hard:size}, ceiling={ceiling:size})",
         "Memory pressure {old} -> {new}: current {current}, soft {soft}, hard {hard}, "
         "ceiling {ceiling}"),
        ("Memory pressure after hot-cache shrink: {old:pressure} -> {new:pressure} "
         "(current={current:size}, freed_hot={freed:size})",
         "Memory pressure after hot cache shrink {old} -> {new}: current {current}, freed {freed}"),
        ("Memory pressure post-eviction: {old:pressure} -> {new:pressure} (current={current:size})",
         "Memory pressure after eviction {old} -> {new}: current {current}"),
        ("{level:pressure} memory pressure: deferring enforcement (poll {poll:n}/{of:n}) while pooled "
         "Metal buffers drain on {count:n} scheduler(s)",
         "Memory pressure {level}: enforcement deferred (poll {poll}/{of}) on {count} schedulers"),
        ("Memory guard tier changed: {old:tier} -> {new:tier}", "Memory guard tier {old} -> {new}"),
        ("Memory guard custom ceiling changed: {old:size} -> {new:size}",
         "Memory guard custom ceiling {old} -> {new}"),
        ("Memory guard could not read available memory; using static ceiling fallback: {err:error}",
         "Memory guard could not read available memory; static ceiling used; {err}"),
        ("Memory guard: kernel Metal cap changed at runtime, {old:size} -> {new:size}",
         "Memory guard: kernel Metal cap {old} -> {new}"),
        ("Shrank shared hot cache under memory pressure: freed={freed:size} target_hot={target:size} "
         "protected={kept:n}",
         "Memory pressure shrank the shared hot cache: freed {freed}, target {target}, "
         "protected {kept}"),
        ("Shrank hot cache under memory pressure: freed={freed:size} protected={kept:n}",
         "Memory pressure shrank the hot cache: freed {freed}, protected {kept}"),
        ("Pressure cache reclaim request failed: {err:error}", "Memory cache reclaim failed: {err}"),
        ("Requested pressure cache reclaim on {count:n} scheduler(s) "
         "(⟨freed_hot={freed:size}, ⟩pool={pool:size})",
         "Memory cache reclaim requested on {count} schedulers⟨, freed hot {freed}⟩, pool {pool}"),
        ("Prefill memory guard: {state:switch}", "Prefill memory guard {state}"),
        ("Memory requeue request failed: {err:error}", "Memory requeue failed: {err}"),
        ("Emergency memory abort failed for {why:rest}",
         "Memory emergency abort failed; error text left out"),
        ("Process memory enforcer error: {err:error}", "Memory enforcer error: {err}"),
        ("Aborted {count:n} requests on '{model:model}' before eviction",
         "Memory eviction: stopped {count} requests on {model} first"),
        ("Evicting model '{model:model}' (pressure={level:pressure})",
         "Memory eviction of model {model} (pressure {level})"),
        ("Hard memory pressure: keeping {count:n} request(s) on '{model:model}' queued instead of "
         "aborting",
         "Hard memory pressure: kept {count} requests on {model} queued"),
        ("Hard memory pressure: aborted {count:n} request(s) on '{model:model}' and kept model loaded",
         "Hard memory pressure: stopped {count} requests on {model}, model kept"),
        ("Hard memory pressure: requested abort/unload for '{model:model}' (aborted={count:n})",
         "Hard memory pressure: asked to unload {model}, stopped {count}"),
        ("Aborting in-progress load of '{model:model}' (hard memory pressure)",
         "Hard memory pressure: stopped loading {model}"),
        ("Emergency memory pressure: aborted {count:n} in-flight request(s) (current={current:size}, "
         "ceiling={ceiling:size}); models kept loaded.",
         "Emergency memory pressure: stopped {count} requests, current {current}, ceiling {ceiling}; "
         "models kept"),
        ("Hard memory pressure, no evictable models and no loads in progress: requested idle reclaim "
         "on {count:n} scheduler(s).",
         "Hard memory pressure, nothing to evict: idle reclaim on {count} schedulers"),
        ("Hard memory pressure but no models loaded.", "Hard memory pressure with no models loaded"),
    ),
    *shapes(
        "engine_core",
        ("Aborted {count:n} requests due to memory pressure",
         "Memory pressure: stopped {count} requests"),
        ("Aborted {count:n} requests: {why:rest}", "Stopped {count} requests"),
    ),
    *shapes(
        "scheduler",
        ("[guard:{label:word}] context too large at progress={progress:n} kv_len={kv:n}: {current:num}GB "
         "+ min-chunk transient exceeds prefill safety cap {cap:num}GB ({percent:n}% of effective "
         "ceiling {ceiling:num}GB)",
         "Memory guard: context too large at progress {progress}, kv_len {kv}: {current}GB, cap "
         "{cap}GB ({percent}% of ceiling {ceiling}GB)"),
        ("[guard:{label:word}] admission terms: current={current:num}GB "
         "predicted_transient={predicted:num}GB observed_max_bytes={observed:num}GB "
         "ane_prefill_transient_bytes={ane:num}GB",
         "Memory guard admission: current {current}GB, predicted {predicted}GB, observed max "
         "{observed}GB, ANE {ane}GB"),
        ("Memory admission stalled for {request:drop}: {why:rest}", "Memory admission stalled for a request"),
        ("Store-cache admission stalled for {request:word}: {why:rest} (in_flight={flight:n} "
         "pending_cleanups={pending:n} cap={cap:n})",
         "Memory admission for cache store stalled: in flight {flight}, pending cleanups {pending}, "
         "cap {cap}"),
        ("Prefill interrupted at {done:n}/{of:n} tokens: {count:n} request(s) aborted",
         "Prefill stopped at {done}/{of} tokens: {count} requests stopped"),
        ("Preflight rejected ({tokens:n} tokens, cached={cached:n}, request_id={why:rest}",
         "Memory guard refused a request: {tokens} tokens, {cached} cached"),
        ("Preflight safety-cap rejected ({tokens:n} tokens, cached={cached:n}, request_id={why:rest}",
         "Memory guard safety cap refused a request: {tokens} tokens, {cached} cached"),
        ("Request {request:drop} rejected by prefill memory guard before its cached prefix was "
         "restored: {why:rest}",
         "Memory guard refused a request before restoring its cached prefix"),
        ("Request {request:drop} rejected by prefill memory guard: {why:rest}",
         "Memory guard refused a request"),
        ("Chunked prefill capacity rejected for {why:rest}", "Prefill capacity refused a request"),
        ("Chunked prefill (first chunk) capacity rejected for {why:rest}",
         "Prefill capacity refused a request"),
        ("Prefill capacity rejected for {why:rest}", "Prefill capacity refused a request"),
        ("Chunked prefill failed for {why:rest}", "Request failed in prefill; error text left out"),
        ("Chunked prefill (first chunk) failed for {why:rest}",
         "Request failed in prefill; error text left out"),
        ("Prefill failed for {why:rest}", "Request failed in prefill; error text left out"),
        ("Paused chunked prefill request {request:drop} for LRU eviction (reason={why:rest}",
         "Request paused in prefill to evict a model"),
        ("Paused request {request:drop} for prefill LRU eviction (reason={why:rest}",
         "Request paused to evict a model"),
        ("Prefill for {request:word} exhausted {count:n} memory-pressure retries; failing with a "
         "clean error.", "Request failed after {count} memory-pressure retries"),
        ("Requeued {request:word} for prefill retry {retry:n}/{of:n} after memory pressure.",
         "Request queued again after memory pressure, retry {retry} of {of}"),
        ("Memory pressure: requeued {count:n} request(s) in {seconds:num}s; tokens kept in the SSD "
         "cache: {why:rest}", "Memory pressure: {count} requests queued again in {seconds}s"),
        ("Evicted {count:n} blocks permanently (~{freed:size} estimated)",
         "Evicted {count} blocks permanently, about {freed}"),
        ("Evicted {count:n} blocks from index (data preserved on paged SSD, ~{freed:size} metadata "
         "freed)", "Evicted {count} blocks from the index, kept on disk, about {freed} freed"),
    ),
    *shapes(
        "engine_pool",
        ("Loading model: {model:model}", "Loading model {model}"),
        ("Loading model as LM (force_lm=True): {model:model}", "Loading model {model} as LM"),
        ("Loaded model: {model:model} (actual: {actual:size}, local estimate: {estimate:size}, "
         "full model: {full:size}, total: {total:size})",
         "Loaded model {model}: actual {actual}, local estimate {estimate}, full {full}, "
         "total {total}"),
        ("Successfully loaded {model:model} as VLM (fallback from force_lm)", "Loaded model {model} as VLM"),
        ("Successfully loaded {model:model} as LLM (fallback from VLM)", "Loaded model {model} as LLM"),
        ("Preloading pinned model: {model:model}", "Loading pinned model {model}"),
        ("Failed to preload pinned model {model:model}: {err:error}",
         "Load of pinned model {model} failed: {err}"),
        ("Model load failed for '{model:model}'; caching failure until next discovery refresh",
         "Load of model {model} failed"),
        ("Model load for '{model:model}' ran out of Metal memory",
         "Load of model {model} ran out of Metal memory"),
        ("Model load aborted by memory enforcer: {model:model}",
         "Load of model {model} stopped by the memory guard"),
        ("VLM loading failed for {model:model}, falling back to LLM: {err:error}",
         "Load of model {model} as VLM failed, trying LLM: {err}"),
        ("LM loading failed for VLM model {model:model} (force_lm=True), falling back to VLM engine: "
         "{err:error}",
         "Load of model {model} as LM failed, trying VLM: {err}"),
        ("Skipping load retry for '{model:model}' after cached failure: {why:rest}",
         "Load of model {model} skipped after an earlier failure"),
        ("Unloading model: {model:model} (immediate abort)", "Unloading model {model}"),
        ("Unloading VLM engine for {model:model} (force_lm=True, reloading as LM)",
         "Unloading model {model} to reload as LM"),
        ("Unloading pending model '{model:model}' after activity drained ({why:rest}",
         "Unloading pending model {model}"),
        ("Unloaded model: {model:model}, freed={freed:size} (expected>={expected:size}), "
         "active_memory: {active:size} (settled)",
         "Unloaded model {model}: freed {freed}, expected {expected}, active {active}"),
        ("Unloaded {engine:engine} model: {model:model}, released its process ({planned:size} planned)",
         "Unloaded {engine} model {model}: {planned} planned"),
        ("Single model mode: unloading '{model:model}' for '{next:model}'",
         "Single model mode: unloading {model} for {next}"),
        ("TTL expired for model '{model:model}' (idle {idle:num}s > ttl {ttl:num}s)",
         "Model {model} idle {idle}s, past its {ttl}s TTL"),
        ("Evicting '{victim:model}' to fit '{model:model}' under the admission soft target "
         "({projected:size} > {target:size})",
         "Memory eviction of {victim} to fit {model}: {projected} over {target}"),
        ("Evicting idle model '{victim:model}' for prefill headroom on '{model:model}' "
         "(request={request:word}, projected={projected:size} > target={target:size})",
         "Memory eviction of idle {victim} for prefill on {model}: {projected} over {target}"),
        ("Released {freed:size} of hot cache for prefill request {request:word} on '{model:model}'",
         "Memory: released {freed} of hot cache for prefill on {model}"),
    ),
]
