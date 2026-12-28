-- Regression tests for the job_submit.lua site policy.
--
--   python3 roles/slurm/tests/render_job_submit.py roles/slurm/tests/job_submit_policy.yml > /tmp/js.lua
--   lua5.4 roles/slurm/tests/job_submit_test.lua /tmp/js.lua
--
-- (scripts/check.sh does both: the tests run on the template rendered as the role renders it.)
-- The plugin under test is loaded as a string with its [1] site block swapped for the
-- one each scenario declares, so these tests exercise the plugin BODY and stay valid
-- for any cluster's copy of the file. Nothing here talks to Slurm: the slurm.* table
-- is stubbed, exactly as the plugin sees it inside slurmctld.
--
-- The case that matters most is section A. A GrpTRES limit written against a typed
-- TRES (gres/gpu:<type>) is checked against the job's REQUESTED TRES, so an untyped
-- "--gres=gpu:4" requests zero of it and starts however full the QoS already is. Every
-- request must therefore leave this plugin carrying its GPU type. If section A ever
-- fails, per-type GPU quotas are silently unenforced.

local plugin_path = assert(arg[1], "usage: job_submit_test.lua RENDERED_JOB_SUBMIT.lua")
local fh = assert(io.open(plugin_path, "r"), "cannot open " .. plugin_path)
local PLUGIN = fh:read("*a")
fh:close()

local load_chunk = loadstring or load   -- 5.1 vs 5.2+
local LOG = {}

-- Replace the [1] site block, then load the result as a fresh plugin instance. NAMES: the
-- order the site has its partitions and GPU types in, as a Lua list's text; none when nil.
local function with_site(site_block, names)
    local body, n = PLUGIN:gsub("%-%- %[1%] Site configuration.-local GPU_JOBS_USE_DEFAULTS%s*=%s*%a+",
                                function() return site_block end, 1)
    assert(n == 1, "could not locate the [1] site block in " .. plugin_path)
    if names then
        body, n = body:gsub("local NAMES_SHOWN%s*=%s*{[^}]*}", "local NAMES_SHOWN = {" .. names .. "}", 1)
        assert(n == 1, "could not locate NAMES_SHOWN in " .. plugin_path)
    end
    LOG = {}
    slurm = {
        SUCCESS = 0,
        ERROR = -1,
        NO_VAL = 4294967294,
        NO_VAL16 = 65534,
        log_error = function() end,
        log_user = function(fmt, ...)
            local ok, s = pcall(string.format, fmt, ...)
            LOG[#LOG + 1] = ok and s or fmt
        end,
    }
    assert(load_chunk(body, "job_submit"))()
end

local pass, fail = 0, 0
local function check(name, got, want)
    if got == want then
        pass = pass + 1
    else
        fail = fail + 1
        print(string.format("  FAIL %-56s got=%-26s want=%s",
                            name, tostring(got), tostring(want)))
    end
end
-- True when any message the user was shown matches pattern.
local function logged(pattern)
    for _, line in ipairs(LOG) do
        if string.find(line, pattern) then return true end
    end
    return false
end
-- A job_desc or job_rec as slurmctld hands it over (job_submit_lua.c, slurm_lua.c):
-- "gres" is no field of its own. It reads tres_per_node, and a write puts "gres/"
-- before each token (gres_prepend_tres_type, src/interfaces/gres.c). A table given
-- with "gres" holds it in tres_per_node after any tres_per_node, the order sbatch
-- builds (--gpus-per-node, then --gres; slurm_opt.c).
local function prepend_gres(v)
    return (("gres/" .. v):gsub(",", ",gres/"):gsub("gres/gres/", "gres/"))
end
local function as_slurm(d)
    if getmetatable(d) ~= nil then return d end
    local g = rawget(d, "gres")
    if g ~= nil then
        rawset(d, "gres", nil)
        local tpn = rawget(d, "tres_per_node")
        rawset(d, "tres_per_node", (tpn and (tpn .. ",") or "") .. prepend_gres(g))
    end
    return setmetatable(d, {
        __index = function(t, k)
            if k == "gres" then return rawget(t, "tres_per_node") end
        end,
        __newindex = function(t, k, v)
            -- slurmctld's setters take a string or a number (luaL_checkstring,
            -- luaL_checknumber): nil ends the hook, and the job is refused.
            if v == nil then error("bad argument #3 to 'newindex' (string expected, got nil)", 2) end
            if k == "gres" then
                rawset(t, "tres_per_node", v ~= "" and prepend_gres(v) or nil)
            else
                rawset(t, k, v)
            end
        end,
    })
end
local PARTS = {}  -- slurmctld's partitions, where a case has them
local function submit(d) LOG = {} return slurm_job_submit(as_slurm(d), PARTS, 1000) end
local function modify(d, rec, uid)
    LOG = {}
    return slurm_job_modify(as_slurm(d), as_slurm(rec or {}), {}, uid or 1000)
end
local function submit_as_root(d) LOG = {} return slurm_job_submit(as_slurm(d), {}, 0) end

-- Two GPU types, one partition each: the most common cluster shape, and the one the
-- section A bypass applies to.
local TWO_TYPES = [[
local CPU_PARTITIONS        = "cpu,gpu-a100,gpu-h100"
local DEFAULT_GPU_TYPE      = "a100"
local GPU_TYPE_TO_PARTITION = { ["a100"] = "gpu-a100", ["h100"] = "gpu-h100" }
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]]

local t

print("== A. quota bypass: explicit partition + untyped GPU request ==")
with_site(TWO_TYPES)
t = {partition = "gpu-a100", gres = "gpu:4"}
check("A1 --partition + --gres=gpu:N", submit(t), slurm.SUCCESS)
check("A1 type stamped on", t.gres, "gres/gpu:a100:4")
check("A1 partition respected", t.partition, "gpu-a100")
t = {partition = "gpu-h100", gres = "gpu:2"}
check("A2 other type's partition", submit(t), slurm.SUCCESS)
check("A2 stamped with that type", t.gres, "gres/gpu:h100:2")
t = {partition = "gpu-a100", tres_per_node = "gres/gpu=4"}
check("A3 --gpus-per-node", submit(t), slurm.SUCCESS)
check("A3 stamped", t.tres_per_node, "gres/gpu:a100:4")
t = {partition = "gpu-a100", tres_per_job = "gres/gpu=8"}
check("A4 --gpus / -G", submit(t), slurm.SUCCESS)
check("A4 stamped and held per node", t.tres_per_node, "gres/gpu:a100:8")
check("A4 on one node", t.max_nodes, 1)
t = {partition = "gpu-h100", tres_per_task = "gres/gpu=1"}
check("A5 --gpus-per-task", submit(t), slurm.SUCCESS)
check("A5 stamped", t.tres_per_task, "gres/gpu:h100:1")
t = {partition = "gpu-a100", tres_per_socket = "gres/gpu=2", sockets_per_node = 2}
check("A6 --gpus-per-socket", submit(t), slurm.SUCCESS)
check("A6 stamped", t.tres_per_socket, "gres/gpu:a100:2")

print("== B. default routing when no partition was given ==")
t = {gres = "gpu:4"}
check("B1 untyped gres", submit(t), slurm.SUCCESS)
check("B1 default partition", t.partition, "gpu-a100")
check("B1 default type stamped", t.gres, "gres/gpu:a100:4")
t = {tres_per_job = "gres/gpu=4"}
check("B2 untyped --gpus", submit(t), slurm.SUCCESS)
check("B2 default partition", t.partition, "gpu-a100")
check("B2 stamped", t.tres_per_node, "gres/gpu:a100:4")
t = {gres = "gpu:h100:2"}
check("B3 typed request routes by type", submit(t), slurm.SUCCESS)
check("B3 partition from type", t.partition, "gpu-h100")
check("B3 request untouched", t.gres, "gres/gpu:h100:2")
t = {cpus_per_task = 8}
check("B4 CPU-only job", submit(t), slurm.SUCCESS)
check("B4 gets CPU partitions", t.partition, "cpu,gpu-a100,gpu-h100")
t = {partition = "cpu", cpus_per_task = 8}
check("B5 CPU-only with own partition", submit(t), slurm.SUCCESS)
check("B5 untouched", t.partition, "cpu")

print("== C. already-typed requests are never rewritten ==")
t = {partition = "gpu-a100", gres = "gpu:a100:4"}
check("C1 typed gres", submit(t), slurm.SUCCESS)
check("C1 unchanged", t.gres, "gres/gpu:a100:4")
t = {partition = "gpu-h100", tres_per_node = "gres/gpu:h100=2"}
check("C2 typed tres_per_node", submit(t), slurm.SUCCESS)
check("C2 unchanged", t.tres_per_node, "gres/gpu:h100=2")

print("== D. requests that cannot be satisfied are rejected at submit ==")
t = {partition = "gpu-a100", gres = "gpu:v100:4"}
check("D1 unknown GPU type", submit(t), slurm.ERROR)
check("D1 message lists valid types", LOG[1],
      "Unknown GPU type 'v100'. Valid types: a100, h100.")
with_site(TWO_TYPES, [["gpu-h100", "gpu-a100", "h100"]])
submit({partition = "gpu-a100", gres = "gpu:v100:4"})
check("D1 in the site's order, one it does not name last", LOG[1],
      "Unknown GPU type 'v100'. Valid types: h100, a100.")
with_site(TWO_TYPES)
t = {gres = "gpu:a100:1", tres_per_node = "gres/gpu:h100=1"}
check("D2 two GPU types in one job", submit(t), slurm.ERROR)
t = {partition = "cpu,gpu-a100,gpu-h100", gres = "gpu:1"}
check("D3 untyped across mixed partitions", submit(t), slurm.ERROR)
t = {partition = "cpu", gres = "gpu:1"}
check("D4 GPU request on a GPU-less partition", submit(t), slurm.ERROR)

print("== E. every GPU token keeps its own count ==")
t = {partition = "gpu-a100", gres = "gpu:4", tres_per_task = "gres/gpu=1"}
check("E1 two GPU flags on one job", submit(t), slurm.SUCCESS)
check("E1 gres count preserved", t.gres, "gres/gpu:a100:4")
check("E1 per-task count preserved", t.tres_per_task, "gres/gpu:a100:1")
t = {partition = "gpu-a100", tres_per_task = "cpu=4,gres/gpu=2"}
check("E2 --tres-per-task with cpu", submit(t), slurm.SUCCESS)
check("E2 only the gpu token touched", t.tres_per_task, "cpu=4,gres/gpu:a100:2")
t = {partition = "gpu-a100", gres = "gpu:2,shard:8"}
check("E3 gres with another resource", submit(t), slurm.SUCCESS)
check("E3 other resource untouched", t.gres, "gres/gpu:a100:2,gres/shard:8")
t = {partition = "gpu-a100", gres = "gpu"}
check("E4 bare 'gpu' means one", submit(t), slurm.SUCCESS)
check("E4 stamped as 1", t.gres, "gres/gpu:a100:1")

print("== F. resources whose name merely contains 'gpu' are not GPU requests ==")
t = {partition = "cpu", gres = "mygpu:2"}
check("F1 mygpu", submit(t), slurm.SUCCESS)
check("F1 untouched", t.gres, "gres/mygpu:2")
check("F1 partition untouched", t.partition, "cpu")
t = {gres = "gpufoo:1"}
check("F2 gpufoo", submit(t), slurm.SUCCESS)
check("F2 treated as a CPU job", t.partition, "cpu,gpu-a100,gpu-h100")

print("== G. scontrol update cannot strip the type back off ==")
t = {tres_per_node = "gres/gpu=4"}
check("G1 update to an untyped request", modify(t, {partition = "gpu-a100"}, 0), slurm.SUCCESS)
check("G1 re-stamped from the job's partition", t.tres_per_node, "gres/gpu:a100:4")
t = {gres = "gpu:2"}
check("G2 update on an h100 job", modify(t, {partition = "gpu-h100"}, 0), slurm.SUCCESS)
check("G2 stamped", t.gres, "gres/gpu:h100:2")
t = {partition = "gpu-h100", gres = "gpu:2"}
check("G3 update moves partition too", modify(t, {partition = "gpu-a100"}, 0), slurm.SUCCESS)
check("G3 uses the new partition", t.gres, "gres/gpu:h100:2")
t = {gres = "gpu:a100:4"}
check("G4 already typed", modify(t, {partition = "gpu-a100"}, 0), slurm.SUCCESS)
check("G4 unchanged", t.gres, "gres/gpu:a100:4")
-- Above as root, who may change a GPU job and still gets the type stamped; anyone
-- else may not change a GPU job's GPUs at all, so nothing can strip the type off.
t = {tres_per_node = "gres/gpu=4"}
check("G5 a user may not change a GPU job's GPUs", modify(t, {partition = "gpu-a100", gres = "gpu:a100:2"}), slurm.ERROR)
t = {time_limit = 120}
check("G5 non-GPU update is a no-op", modify(t, {partition = "gpu-a100"}), slurm.SUCCESS)
t = {gres = "gpu:4"}
check("G6 untypeable partition", modify(t, {partition = "cpu"}), slurm.ERROR)
t = {gres = "gpu:v100:4"}
check("G7 unknown type", modify(t, {partition = "gpu-a100"}), slurm.ERROR)

print("== H. several partitions may hold the same GPU type ==")
with_site([[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "h100"
local GPU_TYPE_TO_PARTITION = {
    ["h100"] = { "h100-long", "h100-short", "h100-debug" },
    ["a100"] = "a100",
}
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]])
t = {partition = "h100-short", gres = "gpu:2"}
check("H1 untyped on a secondary partition", submit(t), slurm.SUCCESS)
check("H1 stamped from it", t.gres, "gres/gpu:h100:2")
t = {partition = "h100-debug", tres_per_job = "gres/gpu=1"}
check("H2 third partition of the type", submit(t), slurm.SUCCESS)
check("H2 stamped", t.tres_per_node, "gres/gpu:h100:1")
t = {gres = "gpu:h100:4"}
check("H3 typed, no partition", submit(t), slurm.SUCCESS)
check("H3 routes to every partition of the type", t.partition,
      "h100-long,h100-short,h100-debug")
t = {partition = "h100-short,h100-long", gres = "gpu:1"}
check("H4 two partitions, same type", submit(t), slurm.SUCCESS)
check("H4 resolvable, stamped", t.gres, "gres/gpu:h100:1")
t = {partition = "h100-short,a100", gres = "gpu:1"}
check("H5 two partitions, different types", submit(t), slurm.ERROR)

print("== I. clusters without typed limits can opt out of strictness ==")
with_site([[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "v100"
local GPU_TYPE_TO_PARTITION = { ["v100"] = "gpu" }
local STRICT_GPU_TYPE = false
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]])
t = {partition = "mixed-gpu", gres = "gpu:2"}
check("I1 unresolvable partition allowed", submit(t), slurm.SUCCESS)
check("I1 left untyped by design", t.gres, "gres/gpu:2")
check("I1 user is told", logged("^Note, no refusal: GPU type unspecified"), true)
check("I1 partition untouched", t.partition, "mixed-gpu")
-- Without strictness an untyped request is still held to the per-node counts.
t = {partition = "mixed-gpu", gres = "gpu:3"}
check("I2 untyped, 3 per node refused", submit(t), slurm.ERROR)

print("== J. each rule can be disabled with \"\" ==")
with_site([[
local CPU_PARTITIONS        = ""
local DEFAULT_GPU_TYPE      = ""
local GPU_TYPE_TO_PARTITION = { ["a40"] = "gpu" }
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]])
t = {cpus_per_task = 4}
check("J1 CPU job with CPU_PARTITIONS off", submit(t), slurm.SUCCESS)
check("J1 no partition assigned", t.partition, nil)
t = {gres = "gpu:a40:2"}
check("J2 typed request still routes", submit(t), slurm.SUCCESS)
check("J2 partition from type", t.partition, "gpu")
t = {gres = "gpu:2"}
check("J3 untyped, no default, strict: rejected", submit(t), slurm.ERROR)
check("J3 left untyped", t.gres, "gres/gpu:2")

print("== K. GPU type names as NVIDIA autodetect emits them ==")
with_site([[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "a100_80gb"
local GPU_TYPE_TO_PARTITION = {
    ["a100_80gb"] = "a100", ["rtx-a6000"] = "rtx", ["gh200.1"] = "gh",
}
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]])
t = {partition = "a100", gres = "gpu:8"}
check("K1 underscore type", submit(t), slurm.SUCCESS)
check("K1 stamped", t.gres, "gres/gpu:a100_80gb:8")
t = {gres = "gpu:rtx-a6000:1"}
check("K2 hyphen type", submit(t), slurm.SUCCESS)
check("K2 routed", t.partition, "rtx")
t = {gres = "gpu:gh200.1:1"}
check("K3 dot type", submit(t), slurm.SUCCESS)
check("K3 routed", t.partition, "gh")

-- The shape this policy was written for: one GPU type split over two partitions only
-- for their different per-node defaults, routed by type and sized by those defaults.
local SPLIT_POOL = [[
local CPU_PARTITIONS        = "a10-1,a10-2,a30-1"
local GPU_TYPE_TO_PARTITION = {
    ["a10"]     = { "a10-1", "a10-2" },
    ["a30"] = "a30-1",
}
local DEFAULT_GPU_TYPE      = "a10"
local STRICT_GPU_TYPE       = true
local FORCE_GPU_PARTITION   = true
local GPU_JOBS_USE_DEFAULTS = true]]
local NO_VAL, NO_VAL16 = 4294967294, 65534
local A10 = "a10-1,a10-2"

print("== L. FORCE_GPU_PARTITION: a GPU job runs on every partition of its type ==")
with_site(SPLIT_POOL)
t = {partition = "a10-1", gres = "gres/gpu:a10:4"}
check("L1 typed job pinned to one partition", submit(t), slurm.SUCCESS)
check("L1 widened to the whole type", t.partition, A10)
check("L1 user is told", logged("ignored partition 'a10%-1'"), true)
t = {partition = "a10-2", gres = "gpu:2"}
check("L2 untyped on one partition", submit(t), slurm.SUCCESS)
check("L2 typed from it", t.gres, "gres/gpu:a10:2")
check("L2 widened", t.partition, A10)
t = {partition = "a30-1", gres = "gpu:a10:1"}
check("L3 type and partition disagree", submit(t), slurm.SUCCESS)
check("L3 the type wins", t.partition, A10)
t = {partition = "nosuch", gres = "gpu:1"}
check("L4 untyped on a GPU-less partition", submit(t), slurm.SUCCESS)
check("L4 falls back to the default type", t.gres, "gres/gpu:a10:1")
check("L4 routed by it", t.partition, A10)
t = {partition = A10, gres = "gpu:a30:1"}
check("L5 typed, named the wrong type's partitions", submit(t), slurm.SUCCESS)
check("L5 rerouted", t.partition, "a30-1")
t = {partition = A10, gres = "gpu:a10:1"}
check("L6 already the full list", submit(t), slurm.SUCCESS)
check("L6 nothing to report", #LOG, 0)
t = {partition = "a10-1", cpus_per_task = 8}
check("L7 CPU job keeps its partition", submit(t), slurm.SUCCESS)
check("L7 untouched", t.partition, "a10-1")

print("== M. GPU_JOBS_USE_DEFAULTS at submit ==")
-- The script behind the incident: pinned partition, its own CPUs and memory.
t = {partition = "a10-1", gres = "gres/gpu:a10:4", cpus_per_task = 16,
     tres_per_task = "cpu=16", min_cpus = 16, min_mem_per_node = 131072,
     bitflags = 32768}
check("M1 --mem on a GPU job", submit(t), slurm.ERROR)
check("M1 tells the user why", logged("^GPU jobs take memory"), true)
check("M1 worded for a submission", logged("and submit again%.$"), true)
check("M1 nothing rewritten before rejecting", t.partition, "a10-1")
t = {partition = "a10-1", gres = "gres/gpu:a10:4", cpus_per_task = 16,
     tres_per_task = "cpu=16", min_cpus = 16, pn_min_cpus = 16, bitflags = 32768 + 16384}
check("M2 same job without --mem", submit(t), slurm.SUCCESS)
check("M2 -c dropped", t.cpus_per_task, NO_VAL16)
check("M2 -c dropped from tres_per_task", t.tres_per_task, "")
check("M2 min_cpus left to Slurm", t.min_cpus, NO_VAL)
check("M2 JOB_CPUS_SET cleared, others kept", t.bitflags, 16384)
check("M2 routed", t.partition, A10)
check("M2 user is told", logged("ignored %-%-cpus%-per%-task%.$"), true)
t = {gres = "gpu:a10:1", min_mem_per_cpu = 8000}
check("M3 --mem-per-cpu", submit(t), slurm.ERROR)
t = {gres = "gpu:a10:1", mem_per_tres = "gres/gpu:65536"}
check("M4 --mem-per-gpu", submit(t), slurm.ERROR)
t = {gres = "gpu:a10:1", min_mem_per_node = 0}
check("M5 --mem=0 (whole node)", submit(t), slurm.ERROR)
t = {gres = "gpu:a10:2", cpus_per_tres = "gres/gpu:12"}
check("M6 --cpus-per-gpu", submit(t), slurm.SUCCESS)
check("M6 dropped", t.cpus_per_tres, "")
t = {gres = "gpu:a10:1", shared = 0}
check("M7 --exclusive", submit(t), slurm.SUCCESS)
check("M7 dropped", t.shared, NO_VAL16)
t = {gres = "gpu:a10:1", pn_min_cpus = 40, max_cpus = 40}
check("M8 --mincpus", submit(t), slurm.SUCCESS)
check("M8 user is told", logged("ignored %-%-mincpus%.$"), true)
check("M8 dropped", t.pn_min_cpus, NO_VAL16)
check("M8 max_cpus dropped", t.max_cpus, NO_VAL)
t = {tres_per_task = "cpu=8,gres/gpu=1", num_tasks = 4}
check("M9 --tres-per-task=cpu=8,gres/gpu=1", submit(t), slurm.SUCCESS)
check("M9 cpu token gone, the GPUs asked for per node", t.tres_per_task, "")
check("M9 typed, one for each task", t.tres_per_node, "gres/gpu:a10:4")
-- Fewer CPUs used a core take whole cores for the same CPUs (job_mgr_determine_cpus_per_core):
-- --threads-per-core is reset, --ntasks-per-core (which Lua cannot reset) rejected;
-- --hint=nomultithread sets both.
t = {gres = "gpu:a10:1", threads_per_core = 1}
check("M9b --threads-per-core", submit(t), slurm.SUCCESS)
check("M9b dropped", t.threads_per_core, NO_VAL16)
check("M9b user is told", logged("ignored %-%-threads%-per%-core%.$"), true)
t = {gres = "gpu:a10:1", ntasks_per_core = 1}
check("M9b --ntasks-per-core", submit(t), slurm.ERROR)
check("M9b user is told why", logged("ntasks%-per%-core"), true)
t = {gres = "gpu:a10:1", threads_per_core = 1, ntasks_per_core = 1}
check("M9b --hint=nomultithread", submit(t), slurm.ERROR)
t = {partition = "a10-1", cpus_per_task = 8, threads_per_core = 1, ntasks_per_core = 1}
check("M9b a CPU job keeps its own layout", submit(t), slurm.SUCCESS)
check("M9b its --threads-per-core kept", t.threads_per_core, 1)
t = {threads_per_core = 1}
check("M9b on update, reset", modify(t, {tres_per_node = "gres/gpu:a10:1", script = "#!/bin/sh"}), slurm.SUCCESS)
check("M9b on update, dropped", t.threads_per_core, NO_VAL16)
-- What sbatch sends for options left unset: the NO_VAL family, not nil.
t = {gres = "gres/gpu:a10:4", cpus_per_task = NO_VAL16, pn_min_cpus = NO_VAL16,
     shared = NO_VAL16, num_tasks = NO_VAL, ntasks_per_node = NO_VAL16,
     ntasks_per_tres = NO_VAL16, ntasks_per_socket = NO_VAL16, max_cpus = NO_VAL,
     threads_per_core = NO_VAL16, ntasks_per_core = NO_VAL16,
     min_nodes = NO_VAL, min_cpus = 1, bitflags = 0, cpus_per_tres = nil}
check("M10 plain GPU job", submit(t), slurm.SUCCESS)
check("M10 no notes beyond routing", #LOG, 0)
check("M10 min_cpus left to Slurm", t.min_cpus, NO_VAL)
t = {partition = "a10-1", cpus_per_task = 32, min_mem_per_node = 400000}
check("M11 CPU job sizes itself", submit(t), slurm.SUCCESS)
check("M11 -c kept", t.cpus_per_task, 32)
-- A CPU-only job may not take a GPU node to itself (GPU_NODES_SHARED).
for _, s in ipairs({0, 2, 3}) do
    t = {partition = "a10-1", cpus_per_task = 32, shared = s}
    check("M11 --exclusive (shared=" .. s .. ") on a GPU partition refused", submit(t), slurm.ERROR)
end
t = {partition = "a10-1", min_mem_per_node = 0}
check("M11 --mem=0 on a GPU partition refused", submit(t), slurm.ERROR)
t = {partition = "a10-1", shared = 1}
check("M11 --oversubscribe is fine", submit(t), slurm.SUCCESS)
t = {partition = "cpu", shared = 0, min_mem_per_node = 0}
check("M11 a CPU-only partition may be taken whole", submit(t), slurm.SUCCESS)
t = {shared = 0}
check("M11 modify cannot make a CPU job take a GPU node", modify(t, {partition = "a10-1"}), slurm.ERROR)
-- Moved by scontrol update into a GPU partition: the job as it will be, as submit sees it.
check("M12 a --mem=0 CPU job may not move into a GPU partition",
      modify({partition = "a10-1"}, {partition = "cpu", min_mem_per_node = 0}), slurm.ERROR)
check("M12 nor one asking --exclusive in the update",
      modify({partition = "a10-1", shared = 0}, {partition = "cpu"}), slurm.ERROR)
check("M12 the record does not show --exclusive: the update must say it shares",
      modify({partition = "a10-1"}, {partition = "cpu", min_mem_per_node = 8000}), slurm.ERROR)
check("M12 the user reads how", logged("OverSubscribe=yes"), true)
check("M12 with OverSubscribe=yes it moves",
      modify({partition = "a10-1", shared = 1}, {partition = "cpu", min_mem_per_node = 8000}), slurm.SUCCESS)
check("M12 --mem=0 is refused even then",
      modify({partition = "a10-1", shared = 1}, {partition = "cpu", min_mem_per_node = 0}), slurm.ERROR)
check("M12 a move into a CPU partition is free",
      modify({partition = "cpu"}, {partition = "a10-1", min_mem_per_node = 0}), slurm.SUCCESS)
check("M12 root moves anything",
      modify({partition = "a10-1"}, {partition = "cpu", min_mem_per_node = 0}, 0), slurm.SUCCESS)

print("== N. tasks may not outnumber GPUs ==")
t = {gres = "gpu:a10:4", num_tasks = 4}
check("N1 -n = GPUs", submit(t), slurm.SUCCESS)
t = {gres = "gpu:a10:4", num_tasks = 8}
check("N2 -n > GPUs on one node", submit(t), slurm.ERROR)
check("N2 message", LOG[1], "--ntasks=8 exceeds the 4 GPUs requested in total; GPU jobs " ..
      "run at most one task per GPU. Request more GPUs, or more nodes with -N.")
t = {gres = "gpu:a10:4", num_tasks = 8, min_nodes = 2}
check("N3 -n 8 over -N 2", submit(t), slurm.SUCCESS)
t = {gres = "gpu:a10:4", ntasks_per_node = 4, min_nodes = 2}
check("N4 --ntasks-per-node = GPUs per node", submit(t), slurm.SUCCESS)
t = {gres = "gpu:a10:4", ntasks_per_node = 5}
check("N5 --ntasks-per-node > GPUs per node", submit(t), slurm.ERROR)
check("N5 message", LOG[1], "--ntasks-per-node=5 exceeds the 4 GPUs requested per node; " ..
      "GPU jobs run at most one task per GPU. Request more GPUs per node.")
t = {tres_per_job = "gres/gpu:a10=4", ntasks_per_node = 4}
check("N6 --gpus=4 with 4 tasks per node", submit(t), slurm.SUCCESS)
t = {tres_per_job = "gres/gpu:a10=4", num_tasks = 6}
check("N7 --gpus=4 with -n 6", submit(t), slurm.ERROR)
t = {gres = "gpu:a10:4", ntasks_per_tres = 1}
check("N8 --ntasks-per-gpu=1", submit(t), slurm.SUCCESS)
t = {gres = "gpu:a10:4", ntasks_per_tres = 2}
check("N9 --ntasks-per-gpu=2", submit(t), slurm.ERROR)
check("N9 message", LOG[1], "--ntasks-per-gpu=2 is not allowed; GPU jobs run at most " ..
      "one task per GPU.")
t = {tres_per_task = "gres/gpu:a10=1", num_tasks = 8}
check("N10 --gpus-per-task: tasks never outnumber GPUs", submit(t), slurm.SUCCESS)
t = {tres_per_socket = "gres/gpu:a10=2", ntasks_per_socket = 2, sockets_per_node = 2}
check("N11 --gpus-per-socket with matching tasks", submit(t), slurm.SUCCESS)
t = {gres = "gpu:a10:4", ntasks_per_socket = 2}
check("N12 --ntasks-per-socket without --gpus-per-socket", submit(t), slurm.ERROR)
check("N12 message", LOG[1], "--ntasks-per-socket=2 cannot be checked against the GPU " ..
      "count per socket. Request GPUs with --gpus-per-socket.")
-- slurmctld hands Lua 5.3+ floats; messages must still print integers.
t = {gres = "gpu:a10:4", num_tasks = 8.0, min_nodes = 1.0}
check("N12b float inputs", submit(t), slurm.ERROR)
check("N12b printed as integers", logged("^%-%-ntasks=8 exceeds the 4 GPUs"), true)
t = {tres_per_socket = "gres/gpu:a10=2", num_tasks = 4}
check("N13 -n with only --gpus-per-socket: uncheckable", submit(t), slurm.ERROR)
t = {tres_per_job = "gres/gpu:a10=1", num_tasks = 2}
check("N13b singular GPU", submit(t), slurm.ERROR)
check("N13b message", LOG[1], "--ntasks=2 exceeds the 1 GPU requested in total; GPU jobs " ..
      "run at most one task per GPU. Request more GPUs, or more nodes with -N.")
t = {num_tasks = 64}
check("N14 CPU job: any task count", submit(t), slurm.SUCCESS)

print("== O. scontrol update cannot undo the policy ==")
local GPU_REC = {partition = A10, gres = "gres/gpu:a10:4", tres_per_node = "gres/gpu:a10:4"}
t = {partition = "a10-1"}
check("O1 user pins a GPU job to one partition", modify(t, GPU_REC), slurm.SUCCESS)
check("O1 widened back", t.partition, A10)
t = {partition = "a10-2"}
check("O2 root may pin it", modify(t, GPU_REC, 0), slurm.SUCCESS)
check("O2 kept", t.partition, "a10-2")
t = {min_mem_per_node = 200000}
check("O3 user sets memory", modify(t, GPU_REC), slurm.ERROR)
check("O3 worded for an update", logged("Their memory cannot be changed%.$"), true)
t = {cpus_per_task = 32}
check("O4 user sets -c", modify(t, GPU_REC), slurm.SUCCESS)
check("O4 dropped", t.cpus_per_task, NO_VAL16)
t = {min_cpus = 32}
check("O5 user sets NumCPUs", modify(t, GPU_REC), slurm.SUCCESS)
check("O5 dropped", t.min_cpus, NO_VAL)
check("O5 user is told", logged("NumCPUs"), true)
t = {num_tasks = 16}
check("O6 user changes the task count", modify(t, GPU_REC), slurm.ERROR)
t = {time_limit = 60}
check("O7 unrelated update", modify(t, GPU_REC), slurm.SUCCESS)
check("O7 nothing reported", #LOG, 0)
local CPU_REC = {partition = "a10-1"}
t = {gres = "gpu:a10:4"}
check("O8 user adds GPUs to a CPU job", modify(t, CPU_REC), slurm.ERROR)
t = {gres = "gpu:4"}
check("O9 root may, and it is still typed", modify(t, CPU_REC, 0), slurm.SUCCESS)
check("O9 stamped", t.gres, "gres/gpu:a10:4")
t = {cpus_per_task = 64, min_mem_per_node = 300000}
check("O10 CPU job resizes freely", modify(t, CPU_REC), slurm.SUCCESS)
check("O10 kept", t.cpus_per_task, 64)
-- slurmctld's job record carries no task counts, so a change of GPUs or nodes cannot
-- be checked against the tasks again: a user submits again; root may.
t = {gres = "gpu:2"}
check("O11 a user may not change a GPU job's GPUs", modify(t, GPU_REC), slurm.ERROR)
t = {gres = "gpu:2"}
check("O11 root may, and it is stamped", modify(t, GPU_REC, 0), slurm.SUCCESS)
check("O11 stamped from the job's partitions", t.gres, "gres/gpu:a10:2")
t = {min_nodes = 1}
check("O12 a user may not change a GPU job's nodes", modify(t, {partition = A10, tres_per_node = "gres/gpu:a10:8", min_nodes = 2}), slurm.ERROR)
-- An all-digit type is a type: one not configured here is refused by name, never
-- silently rewritten to the default type as an untyped count would be.
t = {gres = "gpu:4090:2"}
check("O13 an all-digit GPU type is read as a type", modify(t, GPU_REC), slurm.ERROR)
check("O13 not rewritten", t.gres, "gres/gpu:4090:2")

print("== Q. GPUs per node are 1, 2, 4 or 8 ==")
local function shape(name, req, want)
    check(name, submit(req), want)
end
shape("Q1 --gres 3 per node refused", {gres = "gpu:a10:3"}, slurm.ERROR)
shape("Q1 --gres 8 per node", {gres = "gpu:a10:8"}, slurm.SUCCESS)
shape("Q2 --gpus-per-node 6 refused", {tres_per_node = "gres/gpu:a10=6"}, slurm.ERROR)
shape("Q3 --gpus=4 without -N", {tres_per_job = "gres/gpu:a10=4"}, slurm.SUCCESS)
shape("Q3 --gpus=16 without -N refused", {tres_per_job = "gres/gpu:a10=16"}, slurm.ERROR)
shape("Q4 --gpus=16 -N 2 is 8 per node", {tres_per_job = "gres/gpu:a10=16", min_nodes = 2}, slurm.SUCCESS)
shape("Q4 --gpus=12 -N 2 is 6 per node, refused", {tres_per_job = "gres/gpu:a10=12", min_nodes = 2}, slurm.ERROR)
shape("Q4 --gpus=9 -N 2 does not split, refused", {tres_per_job = "gres/gpu:a10=9", min_nodes = 2}, slurm.ERROR)
shape("Q5 --gpus-per-task=1 -n 3 refused", {tres_per_task = "gres/gpu:a10=1", num_tasks = 3}, slurm.ERROR)
shape("Q5 --gpus-per-task=2 -n 2", {tres_per_task = "gres/gpu:a10=2", num_tasks = 2}, slurm.SUCCESS)
shape("Q6 --gpus-per-socket without sockets refused", {tres_per_socket = "gres/gpu:a10=2"}, slurm.ERROR)
shape("Q6 --gpus-per-socket=3 x 2 sockets refused", {tres_per_socket = "gres/gpu:a10=3", sockets_per_node = 2}, slurm.ERROR)
check("Q7 the user is told the allowed counts", logged("1, 2, 4, 8"), true)
t = {tres_per_job = "gres/gpu:a10=16", min_nodes = 2}
check("Q8 a total over -N becomes the per-node request", submit(t), slurm.SUCCESS)
check("Q8 per node", t.tres_per_node, "gres/gpu:a10:8")
check("Q8 the total is gone", t.tres_per_job, "")
check("Q8 held to the nodes it was checked for", t.max_nodes, 2)
t = {tres_per_task = "gres/gpu:a10=1", num_tasks = 4}
check("Q9 --gpus-per-task stays on one node", submit(t), slurm.SUCCESS)
check("Q9 one node", t.max_nodes, 1)
shape("Q9 --gpus-per-task over nodes needs --ntasks-per-node",
      {tres_per_task = "gres/gpu:a10=1", num_tasks = 8, min_nodes = 2}, slurm.ERROR)
shape("Q9 with --ntasks-per-node it is even",
      {tres_per_task = "gres/gpu:a10=1", ntasks_per_node = 4, min_nodes = 2}, slurm.SUCCESS)
shape("Q10 no GPUs is fine", {gres = "gpu:a10:0", partition = A10}, slurm.SUCCESS)
t = {tres_per_job = "gres/gpu:a10=12", min_nodes = 2}
check("Q11 refused with the rule, not an internal error", submit(t), slurm.ERROR)
check("Q11 the user reads the rule", logged("A job takes 1, 2, 4, 8 GPUs per node"), true)
check("Q11 no internal failure", logged("failed internally"), false)
-- root takes any count (a node's every GPU, 7 on one), with its type stamped and routed.
t = {gres = "gpu:a10:7"}
check("Q12 root may take 7 GPUs on a node", submit_as_root(t), slurm.SUCCESS)
check("Q12 root's job is routed like any", t.partition, A10)
check("Q12 a user may not", submit({gres = "gpu:a10:7"}), slurm.ERROR)
t = {gres = "gpu:7"}
check("Q12 root's untyped request gets the type", submit_as_root(t), slurm.SUCCESS)
check("Q12 the type is stamped", t.gres:find("a10", 1, true) ~= nil or (t.tres_per_node or ""):find("a10", 1, true) ~= nil, true)
-- root's totals are not checked, so they are not pinned either: a split it never
-- accepted would be cut (9 over 2 nodes as 4 each) and its node count fixed.
t = {tres_per_job = "gres/gpu:a10=9", min_nodes = 2}
LOG = {}
check("Q13 root's uneven total is accepted", slurm_job_submit(t, {}, 0), slurm.SUCCESS)
check("Q13 its total is kept", t.tres_per_job, "gres/gpu:a10=9")
check("Q13 no per-node count made up", t.tres_per_node, nil)
check("Q13 its node count is not pinned", t.max_nodes, nil)
-- A count of 0 asks for no GPU: a CPU job, no type, not routed to a GPU partition.
t = {gres = "gpu:0", partition = "cpu"}
check("Q14 gpu:0 is a CPU job", submit(t), slurm.SUCCESS)
check("Q14 it keeps its partition", t.partition, "cpu")
check("Q14 no type stamped", t.gres, "gres/gpu:0")  -- as slurmctld hands --gres on
t = {tres_per_job = "gres/gpu:a10=0", partition = "cpu"}
check("Q14 --gpus=a10:0 is a CPU job", submit(t), slurm.SUCCESS)
check("Q14 not routed to the type's partition", t.partition, "cpu")
t = {gres = "gpu:a10:0,gpu:h100:0", partition = "cpu"}
check("Q14 two zero tokens are still read", submit(t), slurm.ERROR)

print("== T. every way Slurm reads a GPU request, read the same way ==")
-- slurmctld reads the GPU tokens of tres_per_node/job/task/socket with
-- slurm_get_next_tres (src/common/slurm_protocol_defs.c) and keeps one record per
-- (gpu, type) (_get_next_job_gres, src/interfaces/gres.c): a later token of the same
-- type replaces the count, a count of 0 asks for nothing, a type beside an untyped GPU
-- is refused (_merge_generic_data), and --ntasks-per-gpu alone adds untyped GPUs.
-- GPUs named twice in one field (sbatch writes --gres and --gpus-per-node both into
-- tres_per_node) are refused, so no count is dropped unseen; an untyped GPU in another
-- field than a typed one gets the type.
shape("T1 typed and untyped GPU in one --gres refused", {gres = "gpu:a10:1,gpu:4"}, slurm.ERROR)
check("T1 the user is told GPUs are named twice", logged("more than once"), true)
t = {tres_per_node = "gres/gpu:a10:1", tres_per_task = "gres/gpu:1", num_tasks = 1}
check("T2 typed per node, untyped per task", submit(t), slurm.SUCCESS)
check("T2 the typed one is what is left", t.tres_per_node .. t.tres_per_task, "gres/gpu:a10:1")
t = {gres = "gpu:a10:1", tres_per_job = "gres/gpu:8"}
check("T3 typed per node, untyped total gets the type", submit(t), slurm.SUCCESS)
check("T3 the per-node request kept", t.tres_per_node, "gres/gpu:a10:1")
check("T3 the total gets the type", t.tres_per_job, "gres/gpu:a10:8")
shape("T4 the same type twice refused", {gres = "gpu:a10:2,gpu:a10:3"}, slurm.ERROR)
shape("T5 the same type twice refused, the last count allowed or not",
      {gres = "gpu:a10:3,gpu:a10:2", num_tasks = 2}, slurm.ERROR)
t = {gres = "gpu:4,gpu:2", partition = "a10-1"}
check("T7 an untyped GPU twice refused", submit(t), slurm.ERROR)
t = {tres_per_node = "gres/gpu:a10:1", gres = "gpu:a10:4", num_tasks = 4}
check("T8 --gpus-per-node with --gres refused", submit(t), slurm.ERROR)
t = {num_tasks = 4, ntasks_per_tres = 1}
check("T9 --ntasks-per-gpu alone refused", submit(t), slurm.ERROR)
check("T9 the user is told to request the GPUs", logged("^%-%-ntasks%-per%-gpu without GPUs"), true)
shape("T10 --ntasks-per-gpu with only a 0 GPU token refused",
      {gres = "gpu:a10:0", num_tasks = 4, ntasks_per_tres = 1}, slurm.ERROR)
shape("T11 --ntasks-per-gpu unset (NO_VAL16) is a CPU job",
      {num_tasks = 4, ntasks_per_tres = NO_VAL16}, slurm.SUCCESS)
shape("T12 a count with a unit suffix refused", {gres = "gpu:a10:1k"}, slurm.ERROR)
check("T12 the user is told why", logged("count is not a plain number"), true)
shape("T12b a count with a unit suffix in capitals refused", {gres = "gpu:a10:2KiB"}, slurm.ERROR)
shape("T12c ten digits refused", {gres = "gpu:a10:1000000000"}, slurm.ERROR)
t = {gres = "gpu:4090ti"}
check("T12d a type led by digits is a type", submit(t), slurm.ERROR)
check("T12d refused by name", logged("Unknown GPU type '4090ti'"), true)
shape("T12e all digits after the last ':' is a count", {gres = "gpu:4"}, slurm.SUCCESS)
shape("T13 GRES in capitals refused", {tres_per_node = "GRES/gpu:a10:1"}, slurm.ERROR)
shape("T14 gres:gpu refused", {tres_per_task = "gres:gpu:1", num_tasks = 1}, slurm.ERROR)
shape("T15 bare gpu token in a TRES field refused", {tres_per_job = "gpu:4"}, slurm.ERROR)
shape("T16 GPU in capitals refused", {gres = "GPU:a10:1"}, slurm.ERROR)
shape("T17 two types in one token refused", {gres = "gpu:a10:x:y"}, slurm.ERROR)
shape("T18 an empty type refused", {gres = "gpu::2"}, slurm.ERROR)
shape("T19 a missing count refused", {gres = "gpu:a10:"}, slurm.ERROR)
shape("T20 '=' with no number refused", {tres_per_node = "gres/gpu=a10"}, slurm.ERROR)
-- Legitimate spellings, each as Slurm reads it.
t = {tres_per_node = "gres/gpu:a10=2"}
check("T21 count after '='", submit(t), slurm.SUCCESS)
t = {gres = "gpu:a10"}
check("T22 a type with no count is one GPU", submit(t), slurm.SUCCESS)
check("T22 routed by it", t.partition, A10)
t = {tres_per_task = "license/lic1:1,gres/gpu:a10:1", num_tasks = 2}
check("T23 a license beside the GPU token", submit(t), slurm.SUCCESS)
check("T23 license kept", t.tres_per_task, "license/lic1:1")
check("T23 the GPUs per node", t.tres_per_node, "gres/gpu:a10:2")
t = {tres_per_job = "gres/gpu:a10:16", min_nodes = 2, gres = "nic:1"}
check("T24 a total over -N beside another per-node GRES", submit(t), slurm.SUCCESS)
check("T24 the other GRES is kept", t.tres_per_node, "gres/nic:1,gres/gpu:a10:8")
check("T25 a 0 count asks for no GPU: a CPU job", submit({gres = "gpu:a10:0"}), slurm.SUCCESS)
-- scontrol update: a field given replaces the job's whole value.
t = {tres_per_node = "gres/gpu:a10:0"}
check("T26 a user may not set a GPU job's GPUs to 0", modify(t, GPU_REC), slurm.ERROR)
t = {tres_per_node = "gres/nic:1"}
check("T27 a user may not replace the field holding the GPUs", modify(t, GPU_REC), slurm.ERROR)
t = {tres_per_task = "gres/nic:1"}
check("T28 a field without the job's GPUs may change", modify(t, GPU_REC), slurm.SUCCESS)
t = {tres_per_node = "gres/gpu:a10:4,gres/gpu:2"}
check("T29 root's update mixing typed and untyped refused", modify(t, GPU_REC, 0), slurm.ERROR)
t = {ntasks_per_tres = 1}
check("T30 --ntasks-per-gpu cannot add GPUs to a CPU job", modify(t, CPU_REC, 0), slurm.ERROR)
t = {tres_per_node = "gres/gpu:a10:1k"}
check("T31 an unreadable update refused", modify(t, GPU_REC, 0), slurm.ERROR)

print("== P. a Lua runtime error rejects instead of failing open ==")
local broken = setmetatable({}, {__index = function() error("boom") end})
check("P1 submit", submit(broken), slurm.ERROR)
check("P1 user is told", logged("failed internally"), true)
check("P2 modify", modify(broken, GPU_REC), slurm.ERROR)

print("== R. interactive GPU sessions only on a matching QoS ==")
-- The rendered file's own [1] block, with the rule switched on.
do
    local saved = PLUGIN
    local n
    PLUGIN, n = PLUGIN:gsub('local INTERACTIVE_GPU_QOS%s*=%s*{[^}]*}', 'local INTERACTIVE_GPU_QOS = { "^high_", "^urgent$" }', 1)
    assert(n == 1, "no INTERACTIVE_GPU_QOS line in " .. plugin_path)
    with_site(TWO_TYPES)
    t = {gres = "gpu:a100:1"}
    check("R1 srun/salloc without --qos refused", submit(t), slurm.ERROR)
    check("R1 told to name the team QoS", logged("add %-%-qos=<team QoS>"), true)
    t = {gres = "gpu:a100:1", qos = "low"}
    check("R2 on the default QoS refused", submit(t), slurm.ERROR)
    t = {gres = "gpu:a100:1", qos = "high_t1"}
    check("R3 on a team QoS accepted", submit(t), slurm.SUCCESS)
    t = {gres = "gpu:a100:1", qos = "urgent"}
    check("R3 on the administrators' QoS accepted", submit(t), slurm.SUCCESS)
    t = {gres = "gpu:a100:1", qos = "urgent2"}
    check("R3 on a QoS no pattern matches refused", submit(t), slurm.ERROR)
    t = {gres = "gpu:a100:1", script = "#!/bin/bash\ntrain"}
    check("R4 a batch job needs no team QoS", submit(t), slurm.SUCCESS)
    local waiting = {partition = "gpu-a100", tres_per_node = "gres/gpu:a100:1", qos = "high_t1"}
    local batch = {partition = "gpu-a100", tres_per_node = "gres/gpu:a100:1", qos = "high_t1", script = "#!/bin/sh\n"}
    check("R8 a waiting session stays off the default QoS", modify({qos = "low"}, waiting), slurm.ERROR)
    check("R8 told why", logged("do not run on the default QoS"), true)
    check("R8 to another allowed one it may move", modify({qos = "urgent"}, waiting), slurm.SUCCESS)
    check("R8 another change of it is no matter of the QoS", modify({}, waiting), slurm.SUCCESS)
    check("R8 a batch job moves as it likes", modify({qos = "low"}, batch), slurm.SUCCESS)
    check("R8 a CPU session too", modify({qos = "low"}, {partition = "cpu", qos = "high_t1"}), slurm.SUCCESS)
    check("R8 root moves any", modify({qos = "low"}, waiting, 0), slurm.SUCCESS)
    t = {partition = "cpu"}
    check("R5 an interactive CPU session is not concerned", submit(t), slurm.SUCCESS)
    t = {num_tasks = 1, ntasks_per_tres = 1}
    check("R5b srun --ntasks-per-gpu is no way round it", submit(t), slurm.ERROR)
    -- The GPU diagnostics as srun sends them (cluster_tools.gpu_diag_idle
    -- diag_args): root, no batch script, no --qos, a node's every GPU, exclusive.
    local function diagnosis()
        return {gres = "gpu:a100:7", min_nodes = 1, num_tasks = 1, shared = 0,
                reservation = "gpu-diag-n1", name = "gpu-diag"}
    end
    t = diagnosis()
    check("R6 root's diagnosis runs without a team QoS", submit_as_root(t), slurm.SUCCESS)
    check("R6 and is routed like any", t.partition, "gpu-a100")
    check("R7 a user's same srun is refused", submit(diagnosis()), slurm.ERROR)
    PLUGIN = saved
end

print("== S. submission holds ==")
-- The rendered file with SUBMIT_HOLDS_FILE set, a holds file written here, and a clock
-- the test moves (the plugin reads os.time at each call).
do
    local saved, real_time = PLUGIN, os.time
    local path = os.tmpname()
    local now = 1800000000
    os.time = function() return now end
    local function write(stamp, lines)
        local f = assert(io.open(path, "w"))
        f:write(stamp and ("generated " .. stamp .. "\n") or "", table.concat(lines, "\n"), "\n")
        f:close()
    end
    local max_age = tonumber(PLUGIN:match("local SUBMIT_HOLDS_MAX_AGE%s*=%s*(%d+)"))
    assert(max_age and max_age > 120, "no SUBMIT_HOLDS_MAX_AGE line in " .. plugin_path)
    local n
    PLUGIN, n = PLUGIN:gsub('local SUBMIT_HOLDS_FILE%s*=%s*"[^"]*"', 'local SUBMIT_HOLDS_FILE = "' .. path .. '"', 1)
    assert(n == 1, "no SUBMIT_HOLDS_FILE line in " .. plugin_path)
    write(now - 60, {"1000 Disk at its hard limit: free space to submit again."})
    with_site(TWO_TYPES)
    t = {partition = "cpu"}
    check("S1 a held person's job is refused", submit(t), slurm.ERROR)
    check("S1 told why", logged("free space to submit again"), true)
    t = {partition = "cpu", user_id = 1001}
    check("S2 someone else submits", submit(t), slurm.SUCCESS)
    t = {partition = "cpu", user_id = 1000}
    check("S3 root submitting for a held person is refused", submit_as_root(t), slurm.ERROR)
    write(now, {})
    t = {partition = "cpu"}
    check("S4 read at most once a minute", submit(t), slurm.ERROR)
    now = now + 60
    check("S4 then read again: released", submit({partition = "cpu"}), slurm.SUCCESS)
    write(now + 60 - max_age, {"1000 held"})
    now = now + 60
    check("S5 a file just within submit_holds_max_age holds", submit({partition = "cpu"}), slurm.ERROR)
    now = now + 60
    check("S5 then past it, it holds no one", submit({partition = "cpu"}), slurm.SUCCESS)
    write(nil, {"1000 held"})
    now = now + 60
    check("S6 a file without its stamp holds no one", submit({partition = "cpu"}), slurm.SUCCESS)
    os.remove(path)
    now = now + 60
    check("S7 no file holds no one", submit({partition = "cpu"}), slurm.SUCCESS)
    os.time, PLUGIN = real_time, saved
end

print("== U. read as slurmctld reads it, refused where it cannot be ==")
-- A job_desc as job_submit_lua.c hands it over: "gres" is no field of its own, it reads
-- tres_per_node and writes it back with "gres/" before each token (gres_prepend_tres_type,
-- src/interfaces/gres.c). Values are the wire forms of Slurm 26.05 (xfmt_tres: ':' before
-- a count in tres_per_job/node/socket).
local function real_desc(fields)
    local store = {}
    for k, v in pairs(fields) do store[k] = v end
    return setmetatable({}, {
        __index = function(_, k)
            if k == "gres" then k = "tres_per_node" end
            return store[k]
        end,
        __newindex = function(_, k, v)
            if k == "gres" then
                v = (("gres/" .. v):gsub(",", ",gres/"))
                v = (v:gsub("gres/gres/", "gres/"))
                k = "tres_per_node"
            end
            store[k] = v
        end,
    })
end
with_site(TWO_TYPES)
-- R1: --gpus=<type> without a count is one GPU of that type, never a type renamed.
t = real_desc({tres_per_job = "gres/gpu:a100"})
check("U1 --gpus=a100 (no count)", submit(t), slurm.SUCCESS)
check("U1 one a100 per node", t.tres_per_node, "gres/gpu:a100:1")
check("U1 the total is gone", t.tres_per_job, "")
t = real_desc({tres_per_job = "gres/gpu:h100:4"})
check("U1 --gpus=h100:4", submit(t), slurm.SUCCESS)
check("U1 four h100 per node", t.tres_per_node, "gres/gpu:h100:4")
-- O1: a type named in one option, left out of another: the untyped one gets the type.
t = real_desc({tres_per_node = "gres/gpu:a100:4", tres_per_task = "gres/gpu=1"})
check("U2 --gres=gpu:a100:4 --gpus-per-task=1", submit(t), slurm.SUCCESS)
check("U2 the per-task GPUs are a100 too", t.tres_per_task, "gres/gpu:a100:1")
check("U2 the per-node request kept", t.gres, "gres/gpu:a100:4")
-- O1, O2: GPUs named twice in one option (Slurm keeps the last count): refused.
t = real_desc({tres_per_node = "gres/gpu:a100:1,gres/gpu:4"})
check("U3 typed and untyped in one option refused", submit(t), slurm.ERROR)
check("U3 told why", logged("more than once"), true)
t = real_desc({tres_per_node = "gres/gpu:a100:2,gres/gpu:a100:3"})
check("U4 the same type twice refused", submit(t), slurm.ERROR)
LOG = {}
check("U4 root too", slurm_job_submit(real_desc({tres_per_node = "gres/gpu:a100:2,gres/gpu:a100:3"}), {}, 0),
      slurm.ERROR)
t = real_desc({tres_per_node = "gres/gpu:a100:2,gres/shard:8"})
check("U5 one GPU token beside another resource", submit(t), slurm.SUCCESS)
-- A GPU token of another shape is refused, not guessed at.
t = real_desc({tres_per_node = "gres/gpu:a100:1k"})
check("U6 a count with a unit suffix refused", submit(t), slurm.ERROR)
check("U6 told it cannot be read", logged("is not a GPU request this cluster reads"), true)
t = real_desc({tres_per_job = "gres/gpu:a100:x:2"})
check("U6 a type holding ':' refused", submit(t), slurm.ERROR)
-- The same in scontrol update, root included.
t = real_desc({tres_per_node = "gres/gpu:a100:1,gres/gpu:a100:8"})
check("U7 update naming GPUs twice refused", modify(t, {partition = "gpu-a100"}, 0), slurm.ERROR)
t = real_desc({tres_per_node = "gres/gpu:a100:2", tres_per_task = "gres/gpu=1"})
check("U7 root's update with a typed and an untyped option", modify(t, {partition = "gpu-a100"}, 0), slurm.SUCCESS)
check("U7 the untyped one stamped", t.tres_per_task, "gres/gpu:a100:1")
-- --ntasks-per-gpu alone: slurmctld would add untyped GPUs (gres.c); refused.
t = real_desc({num_tasks = 4, ntasks_per_tres = 1})
check("U10 --ntasks-per-gpu without GPUs refused", submit(t), slurm.ERROR)
check("U10 told to request typed GPUs", logged("asks Slurm for GPUs of no type"), true)
LOG = {}
check("U10 root too", slurm_job_submit(real_desc({num_tasks = 4, ntasks_per_tres = 1}), {}, 0), slurm.ERROR)
check("U10 nor added to a CPU job by update", modify({ntasks_per_tres = 1}, {partition = "cpu"}), slurm.ERROR)
t = real_desc({num_tasks = 4, ntasks_per_tres = slurm.NO_VAL16, partition = "cpu"})
check("U10 unset is a CPU job", submit(t), slurm.SUCCESS)
t = real_desc({tres_per_job = "gres/gpu:a100:4", ntasks_per_tres = 1})
check("U10 with typed GPUs it is a GPU job's layout", submit(t), slurm.SUCCESS)
-- A hook that returns no number: slurmctld would accept it (job_submit_lua.c,
-- "non-numeric return code"); guarded() refuses it.
do
    local saved, n = PLUGIN, nil
    PLUGIN, n = PLUGIN:gsub("return guarded%(job_submit, ", "return guarded(function() end, ", 1)
    assert(n == 1, "no guarded(job_submit, ...) call in " .. plugin_path)
    with_site(TWO_TYPES)
    check("U8 a hook returning nothing is refused", submit({partition = "cpu"}), slurm.ERROR)
    check("U8 user is told", logged("failed internally"), true)
    PLUGIN = saved
end
-- R2: a later component of a heterogeneous job carries no script, batch or not.
do
    local saved, n = PLUGIN, nil
    PLUGIN, n = PLUGIN:gsub('local INTERACTIVE_GPU_QOS%s*=%s*{[^}]*}', 'local INTERACTIVE_GPU_QOS = { "^high_", "^urgent$" }', 1)
    assert(n == 1, "no INTERACTIVE_GPU_QOS line in " .. plugin_path)
    with_site(TWO_TYPES)
    t = real_desc({tres_per_node = "gres/gpu:a100:1", het_job_offset = 1})
    check("U9 a later het component with GPUs, no team QoS", submit(t), slurm.ERROR)
    check("U9 told it is the het component rule", logged("later component of a heterogeneous job"), true)
    t = real_desc({tres_per_node = "gres/gpu:a100:1", het_job_offset = 1, qos = "high_t1"})
    check("U9 on a team QoS accepted", submit(t), slurm.SUCCESS)
    t = real_desc({tres_per_node = "gres/gpu:a100:1", het_job_offset = 0, script = "#!/bin/sh\n"})
    check("U9 the first component of an sbatch het job", submit(t), slurm.SUCCESS)
    t = real_desc({tres_per_node = "gres/gpu:a100:1", het_job_offset = slurm.NO_VAL})
    check("U9 a plain srun keeps the interactive message", submit(t), slurm.ERROR)
    check("U9 interactive message", logged("Interactive GPU jobs"), true)
    PLUGIN = saved
end

-- V: the rules a site may add for everyone: no interactive jobs, CPUs per GPU, partitions
-- for approved people, partitions reached by name only.
do
    local saved = PLUGIN
    local function rule(name, value)
        local n
        PLUGIN, n = PLUGIN:gsub("local " .. name .. "%s*=%s*[^\n]*", function()
            return "local " .. name .. " = " .. value
        end, 1)
        assert(n == 1, "no " .. name .. " line in " .. plugin_path)
    end
    local function access(value)
        local n
        PLUGIN, n = PLUGIN:gsub("local PARTITION_ACCESS%s*=%s*{.-\n}", function()
            return "local PARTITION_ACCESS = " .. value
        end, 1)
        assert(n == 1, "no PARTITION_ACCESS block in " .. plugin_path)
    end
    local ROUTES = [[
local CPU_PARTITIONS        = ""
local DEFAULT_GPU_TYPE      = ""
local GPU_TYPE_TO_PARTITION = { ["a100"] = { "day", "spare", "rush" }, ["h100"] = { "lab" } }
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]]
    local day = os.date("%Y-%m-%d")
    local ended = os.date("%Y-%m-%d", os.time() - 2 * 86400)
    local batch = "#!/bin/sh\n"
    local function job(d) d.script = d.script or batch return real_desc(d) end

    rule("INTERACTIVE_JOBS", "false")
    rule("GPU_NODES_GPU_ONLY", "true")
    rule("MAX_CPUS_PER_GPU", "28")
    rule("CPU_JOBS_USE_DEFAULT_MEMORY", "true")
    rule("NAMED_PARTITIONS", '{ "spare" }')
    access('{ ["rush"] = { ["ann"] = "", ["bob"] = "' .. day .. '", ["cat"] = "' .. ended .. '", ["dan"] = "soon" }, ["lab"] = {} }')
    with_site(ROUTES)

    check("V1 srun of CPUs alone is refused", submit(real_desc({})), slurm.ERROR)
    check("V1 told to use sbatch", logged("sbatch"), true)
    check("V1 a batch CPU job", submit(job({})), slurm.SUCCESS)
    -- GPU_NODES_GPU_ONLY: a GPU partition's cores are all its GPUs'.
    check("V2 a CPU-only job in a GPU partition is refused", submit(job({partition = "day"})), slurm.ERROR)
    check("V2 told where CPU jobs go", logged("CPU partition"), true)
    check("V2 one GPU partition of two is enough", submit(job({partition = "cpu,lab"})), slurm.ERROR)
    check("V2 a CPU partition is free", submit(job({partition = "cpu"})), slurm.SUCCESS)
    check("V2 nor can one move there", modify({partition = "lab", shared = 1}, {partition = "cpu"}), slurm.ERROR)
    check("V1 root's srun", submit_as_root(real_desc({})), slurm.SUCCESS)
    t = real_desc({het_job_offset = 1})
    check("V1 a later het component is the first one's to refuse", submit(t), slurm.SUCCESS)
    check("V1 the first het component without a script", submit(real_desc({het_job_offset = 0})), slurm.ERROR)

    for _, case in ipairs({{"ann", slurm.SUCCESS}, {"bob", slurm.SUCCESS}, {"cat", slurm.ERROR},
                           {"dan", slurm.ERROR}, {"eve", slurm.ERROR}}) do
        t = job({partition = "rush", tres_per_node = "gres/gpu:1", user_name = case[1]})
        check("V2 the approved partition: " .. case[1], submit(t), case[2])
    end
    check("V2 no name, no access", submit(job({partition = "rush"})), slurm.ERROR)
    -- The directory did not answer Slurm: nobody is told to ask for what they may have.
    for _, unnamed in ipairs({false, "", "2001"}) do
        check("V2 no name, refused: " .. tostring(unnamed), submit(job({partition = "rush", user_name = unnamed or nil})), slurm.ERROR)
        check("V2 no name, told why", logged("cannot tell your name now"), true)
        check("V2 no name, not told to ask", logged("ask them"), false)
    end
    check("V2 one closed partition of several", submit(job({partition = "day,rush", user_name = "eve", tres_per_node = "gres/gpu:1"})), slurm.ERROR)
    submit(job({partition = "rush", user_name = "cat"}))
    check("V2 told when it ended", logged("ended on " .. ended:gsub("%-", "%%-")), true)
    check("V2 root", submit_as_root(job({partition = "rush", tres_per_node = "gres/gpu:1"})), slurm.SUCCESS)
    check("V2 moved in by update", modify({partition = "rush"}, {partition = "day", user_name = "eve"}), slurm.ERROR)
    check("V2 moved in by one approved", modify({partition = "rush"}, {partition = "day", user_name = "ann", tres_per_node = "gres/gpu:a100:1"}), slurm.SUCCESS)

    t = job({tres_per_node = "gres/gpu:a100:1"})
    check("V3 a typed job is routed", submit(t), slurm.SUCCESS)
    check("V3 to the partitions not named only", t.partition, "day")
    t = job({tres_per_node = "gres/gpu:2", partition = "spare"})
    check("V3 a named one keeps it", submit(t), slurm.SUCCESS)
    check("V3 and tells the type", t.tres_per_node, "gres/gpu:a100:2")
    check("V3 a type with named partitions only", submit(job({tres_per_node = "gres/gpu:h100:1"})), slurm.ERROR)
    check("V3 told to name one", logged("by name only"), true)

    local function cpus(d) d.tres_per_node, d.partition = "gres/gpu:a100:2", "day" return submit(job(d)) end
    check("V4 at the cap", cpus({num_tasks = 2, cpus_per_task = 28}), slurm.SUCCESS)
    check("V4 past the cap", cpus({num_tasks = 2, cpus_per_task = 29}), slurm.ERROR)
    check("V4 told the cap", logged("at most 28 CPUs per GPU"), true)
    check("V4 over two nodes", cpus({min_nodes = 2, num_tasks = 4, cpus_per_task = 28}), slurm.SUCCESS)
    check("V4 tasks per node", cpus({min_nodes = 2, ntasks_per_node = 2, cpus_per_task = 29}), slurm.ERROR)
    check("V4 cpus per gpu", cpus({cpus_per_tres = "gres/gpu:29"}), slurm.ERROR)
    check("V4 cpus per gpu at the cap", cpus({cpus_per_tres = "gres/gpu:28"}), slurm.SUCCESS)
    check("V4 tres per task", cpus({num_tasks = 1, tres_per_task = "cpu=57"}), slurm.ERROR)
    check("V4 mincpus", cpus({pn_min_cpus = 57}), slurm.ERROR)
    check("V4 a total of GPUs", submit(job({tres_per_job = "gres/gpu:a100:4", partition = "day", cpus_per_task = 112})), slurm.SUCCESS)
    check("V4 GPUs per task", submit(job({tres_per_task = "gres/gpu:a100:1", num_tasks = 4, cpus_per_task = 28, partition = "day"})), slurm.SUCCESS)
    check("V4 nothing asked", cpus({}), slurm.SUCCESS)
    check("V4 a CPU job has no cap", submit(job({num_tasks = 200})), slurm.SUCCESS)
    check("V4 changed by update", modify({cpus_per_task = 64}, {partition = "day", tres_per_node = "gres/gpu:a100:1"}), slurm.ERROR)
    check("V4 a time limit still changes", modify({time_limit = 60}, {partition = "day", tres_per_node = "gres/gpu:a100:1"}), slurm.SUCCESS)
    -- Where Slurm counts --cpus-per-gpu in whole cores of two threads (CORE_CPUS),
    -- the cap is still the job's CPUs: 14 cores a GPU are 28 CPUs; -c stays threads.
    rule("CORE_CPUS", "2")
    with_site(ROUTES)
    check("V4 cores per gpu at the cap", cpus({cpus_per_tres = "gres/gpu:14"}), slurm.SUCCESS)
    check("V4 cores per gpu past it", cpus({cpus_per_tres = "gres/gpu:15"}), slurm.ERROR)
    check("V4 told they are cores", logged("counts whole cores: each gives 2 CPUs"), true)
    check("V4 cpus per task are threads", cpus({num_tasks = 2, cpus_per_task = 28}), slurm.SUCCESS)
    rule("CORE_CPUS", "1")
    with_site(ROUTES)

    -- CPU_JOBS_USE_DEFAULT_MEMORY: a CPU-only job's memory is DefMemPerCPU per CPU.
    check("V5 a CPU job chooses its CPUs", submit(job({partition = "cpu", num_tasks = 4, cpus_per_task = 8})), slurm.SUCCESS)
    check("V5 --mem refused", submit(job({partition = "cpu", min_mem_per_node = 1024})), slurm.ERROR)
    check("V5 told to ask for CPUs", logged("^CPU%-only jobs take memory.*ask for more CPUs"), true)
    check("V5 worded for a submission", logged("and submit again%.$"), true)
    check("V5 --mem-per-cpu refused", submit(job({partition = "cpu", min_mem_per_cpu = 4096})), slurm.ERROR)
    check("V5 --mem-per-gpu refused", submit(job({partition = "cpu", mem_per_tres = "gres/gpu:1024"})), slurm.ERROR)
    check("V5 routed CPU job refused too", submit(job({min_mem_per_node = 1024})), slurm.ERROR)
    check("V5 root's too", submit_as_root(job({partition = "cpu", min_mem_per_node = 1024})), slurm.ERROR)
    check("V5 changed by update", modify({min_mem_per_cpu = 8192}, {partition = "cpu"}), slurm.ERROR)
    check("V5 worded for an update", logged("cannot be changed%.$"), true)
    check("V5 its CPUs change by update", modify({min_cpus = 16}, {partition = "cpu"}), slurm.SUCCESS)
    check("V5 root may change it", modify({min_mem_per_cpu = 8192}, {partition = "cpu"}, 0), slurm.SUCCESS)
    check("V5 a GPU job sizing itself keeps its memory",
          submit(job({tres_per_node = "gres/gpu:a100:1", partition = "day", min_mem_per_node = 1024})), slurm.SUCCESS)

    -- A named-only partition keeps its job under FORCE_GPU_PARTITION too.
    with_site((ROUTES:gsub("FORCE_GPU_PARTITION = false", "FORCE_GPU_PARTITION = true")))
    t = job({tres_per_node = "gres/gpu:a100:1", partition = "spare"})
    check("V5 named only under force", submit(t), slurm.SUCCESS)
    check("V5 stays", t.partition, "spare")
    PLUGIN = saved
end

print("== W. a partition's own GPU counts per node ==")
do
    local saved = PLUGIN
    local function swap(pattern, line)
        local n
        PLUGIN, n = PLUGIN:gsub(pattern, function() return line end, 1)
        assert(n == 1, "no match for " .. pattern .. " in " .. plugin_path)
    end
    -- One type over whole-node and half-node partitions, each with a preemptible twin
    -- reached by name only; no rule for the type's other partitions.
    swap("local GPUS_PER_NODE%s*=%s*[^\n]*", "local GPUS_PER_NODE = { }")
    swap("local GPUS_PER_NODE_BY_PARTITION%s*=%s*{.-\n}",
         'local GPUS_PER_NODE_BY_PARTITION = { ["whole"] = { 8 }, ["half"] = { 4 }, ' ..
         '["whole-bf"] = { 8 }, ["half-bf"] = { 4 } }')
    swap("local NAMED_PARTITIONS%s*=%s*[^\n]*", 'local NAMED_PARTITIONS = { "whole-bf", "half-bf" }')
    with_site([[
local CPU_PARTITIONS        = ""
local DEFAULT_GPU_TYPE      = "h100"
local GPU_TYPE_TO_PARTITION = { ["h100"] = { "whole", "half", "whole-bf", "half-bf" }, ["h200"] = { "big" } }
local STRICT_GPU_TYPE = false
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]])

    t = {gres = "gpu:8"}
    check("W1 8 GPUs, no partition", submit(t), slurm.SUCCESS)
    check("W1 go where 8 are taken", t.partition, "whole")
    check("W1 typed", t.gres, "gres/gpu:h100:8")
    t = {tres_per_job = "gres/gpu=4"}
    check("W2 --gpus=4, no partition", submit(t), slurm.SUCCESS)
    check("W2 go where 4 are taken", t.partition, "half")
    check("W2 held per node", t.tres_per_node, "gres/gpu:h100:4")
    check("W2 on one node", t.max_nodes, 1)
    check("W3 2 GPUs fit no partition", submit({gres = "gpu:2"}), slurm.ERROR)
    check("W3 told each partition's count", logged("whole takes 8, half takes 4"), true)
    check("W4 4 GPUs in the whole-node partition", submit({partition = "whole", gres = "gpu:4"}), slurm.ERROR)
    check("W4 told its count", logged("Partition whole takes 8 GPUs per node"), true)
    t = {partition = "half", gres = "gpu:h100:4"}
    check("W5 4 GPUs in the half-node partition", submit(t), slurm.SUCCESS)
    check("W5 stays", t.partition, "half")
    check("W6 two partitions share no count", submit({partition = "whole,half", gres = "gpu:8"}), slurm.ERROR)
    t = {partition = "whole", tres_per_job = "gres/gpu=16", min_nodes = 2}
    check("W7 16 GPUs over 2 nodes is 8 per node", submit(t), slurm.SUCCESS)
    check("W7 held per node", t.tres_per_node, "gres/gpu:h100:8")
    check("W8 16 GPUs without -N is one node's", submit({partition = "whole", tres_per_job = "gres/gpu=16"}), slurm.ERROR)
    check("W9 a CPU job in a GPU partition", submit({partition = "whole", num_tasks = 4}), slurm.SUCCESS)
    check("W10 root takes any count", submit_as_root({partition = "whole", gres = "gpu:2"}), slurm.SUCCESS)
    t = {partition = "whole-bf", gres = "gpu:8"}
    check("W11 a named-only partition by name", submit(t), slurm.SUCCESS)
    check("W11 typed there", t.gres, "gres/gpu:h100:8")
    check("W12 named only, its own count too", submit({partition = "half-bf", gres = "gpu:8"}), slurm.ERROR)
    local rec = {partition = "half", tres_per_node = "gres/gpu:h100:4"}
    check("W13 a 4-GPU job cannot move to whole nodes", modify({partition = "whole"}, rec), slurm.ERROR)
    check("W13 told why", logged("cannot move to partition 'whole'"), true)
    check("W13 it moves to its twin", modify({partition = "half-bf"}, rec), slurm.SUCCESS)
    check("W13 root moves it anywhere", modify({partition = "whole"}, rec, 0), slurm.SUCCESS)
    t = {partition = "big", gres = "gpu:3"}
    check("W14 no rule for a partition without one", submit(t), slurm.SUCCESS)
    check("W14 typed by its partition", t.gres, "gres/gpu:h200:3")
    PLUGIN = saved
end

print("== X. accounts, QoS by time, licenses and a QoS's own GPU counts ==")
do
    local saved = PLUGIN
    local function swap(pattern, line)
        local n
        PLUGIN, n = PLUGIN:gsub(pattern, function() return line end, 1)
        assert(n == 1, "no match for " .. pattern .. " in " .. plugin_path)
    end
    -- One CPU partition with three time tiers; whole-node and half-node H100 partitions
    -- and an H200 one, where a lab's QoS takes any count; the high QoS and the lab's carry
    -- one license, which a shared partition QoS counts per person.
    swap("local GPUS_PER_NODE%s*=%s*[^\n]*", "local GPUS_PER_NODE = { }")
    swap("local GPUS_PER_NODE_BY_PARTITION%s*=%s*{.-\n}",
         'local GPUS_PER_NODE_BY_PARTITION = { ["x8"] = { 8 }, ["x4"] = { 4 }, ["big"] = { 4, 8 } }')
    swap("local ACCOUNTS%s*=%s*{.-\n}", 'local ACCOUNTS = { ["cpu"] = "cpu", ["gpu"] = "gpu" }')
    swap("local ACCOUNTS_KEPT%s*=%s*[^\n]*", 'local ACCOUNTS_KEPT = { "admin" }')
    swap("local TIME_QOS%s*=%s*{.-\n}",
         'local TIME_QOS = { { "short", "1-00:00:00" }, { "medium", "7-00:00:00" }, { "long", "" } }')
    swap("local QOS_LICENSES%s*=%s*{.-\n}", 'local QOS_LICENSES = { ["high"] = "high", ["lab"] = "high" }')
    swap("local GPU_PARTITION_QOS%s*=%s*[^\n]*", 'local GPU_PARTITION_QOS = "low"')
    swap("local GPUS_PER_NODE_BY_QOS%s*=%s*{.-\n}", 'local GPUS_PER_NODE_BY_QOS = { ["lab"] = { 1, 2, 4, 8 } }')
    with_site([[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "h100"
local GPU_TYPE_TO_PARTITION = { ["h100"] = { "x8", "x4" }, ["h200"] = { "big" } }
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]])

    t = {num_tasks = 4}
    check("X1 a CPU job without --time", submit(t), slurm.SUCCESS)
    check("X1 the CPU partition", t.partition, "cpu")
    check("X1 the first tier", t.qos, "short")
    check("X1 the CPU account", t.account, "cpu")
    t = {num_tasks = 4, time_limit = 1440}
    check("X2 one day is still the first tier", submit(t), slurm.SUCCESS)
    check("X2 short", t.qos, "short")
    t = {num_tasks = 4, time_limit = 1441}
    check("X3 a minute more", submit(t), slurm.SUCCESS)
    check("X3 medium", t.qos, "medium")
    t = {num_tasks = 4, time_limit = 30 * 1440}
    check("X4 thirty days", submit(t), slurm.SUCCESS)
    check("X4 long", t.qos, "long")
    t = {num_tasks = 4, time_limit = 60, qos = "long"}
    check("X5 a QoS named", submit(t), slurm.SUCCESS)
    check("X5 kept", t.qos, "long")
    t = {num_tasks = 4, account = "gpu"}
    check("X6 a CPU job naming the GPU account", submit(t), slurm.SUCCESS)
    check("X6 charged to the CPU account", t.account, "cpu")
    t = {num_tasks = 4, account = "admin"}
    check("X7 a kept account", submit(t), slurm.SUCCESS)
    check("X7 kept", t.account, "admin")
    t = {gres = "gpu:4"}
    check("X8 4 H100 GPUs", submit(t), slurm.SUCCESS)
    check("X8 the half-node partition", t.partition, "x4")
    check("X8 the GPU account", t.account, "gpu")
    check("X8 the GPU partitions' QoS", t.qos, "low")
    check("X8 no license", t.licenses, nil)
    t = {gres = "gpu:8", qos = "high"}
    check("X9 8 GPUs on high", submit(t), slurm.SUCCESS)
    check("X9 the whole-node partition", t.partition, "x8")
    check("X9 one license", t.licenses, "high:1")
    t = {gres = "gpu:8", qos = "high", licenses = "matlab:2,high:5"}
    check("X10 the user's own high licenses", submit(t), slurm.SUCCESS)
    check("X10 only the policy's one, others kept", t.licenses, "matlab:2,high:1")
    t = {partition = "x4", num_tasks = 8}
    check("X11 a CPU job on GPU nodes", submit(t), slurm.SUCCESS)
    check("X11 charged to the account of the nodes it waits for", t.account, "gpu")
    t = {partition = "cpu,x4", num_tasks = 8}
    check("X11 a list with GPU nodes", submit(t), slurm.SUCCESS)
    check("X11 theirs as well", t.account, "gpu")
    check("X11 the GPU partitions' QoS, no time tier", t.qos, "low")
    t = {gres = "gpu:h200:2", qos = "lab"}
    check("X12 the lab's QoS takes 2 GPUs", submit(t), slurm.SUCCESS)
    check("X12 on the H200 partition", t.partition, "big")
    check("X12 with the license", t.licenses, "high:1")
    check("X13 2 GPUs on another QoS", submit({gres = "gpu:h200:2"}), slurm.ERROR)
    check("X13 told the partition's counts", logged("big takes 4 or 8"), true)
    check("X14 the lab's QoS still keeps whole counts", submit({gres = "gpu:h200:3", qos = "lab"}), slurm.ERROR)
    check("X14 told its own counts", logged("QoS lab takes 1 or 2 or 4 or 8"), true)
    t = {num_tasks = 4}
    check("X15 root's CPU job", submit_as_root(t), slurm.SUCCESS)
    check("X15 keeps root's account", t.account, nil)
    check("X15 takes its tier like any", t.qos, "short")
    t = {gres = "gpu:h100:3"}
    check("X15 root's GPU job of any count", submit_as_root(t), slurm.SUCCESS)
    check("X15 takes the GPU partitions' QoS", t.qos, "low")
    check("X15 still no account set", t.account, nil)

    local rec = {partition = "cpu", qos = "short", time_limit = 60}
    t = {time_limit = 3 * 1440}
    check("X16 more time on a tiered job", modify(t, rec), slurm.SUCCESS)
    check("X16 moved to the tier that holds it", t.qos, "medium")
    rec = {partition = "cpu", qos = "long", time_limit = 20 * 1440}
    t = {time_limit = 60}
    check("X17 less time", modify(t, rec), slurm.SUCCESS)
    check("X17 the shortest tier", t.qos, "short")
    -- Slurm lets a person move a waiting job to any account they are in.
    for _, c in ipairs({
        {"a GPU job to the CPU account", {account = "cpu"}, {partition = "x8", qos = "low", account = "gpu", tres_per_node = "gres/gpu:h100:8"}, "gpu"},
        {"a CPU job to the GPU account", {account = "gpu"}, {partition = "cpu", qos = "long", account = "cpu"}, "cpu"},
        {"to a kept account", {account = "admin"}, {partition = "x8", qos = "low", account = "gpu", tres_per_node = "gres/gpu:h100:8"}, "admin"},
        {"a CPU job to GPU nodes", {partition = "x4", shared = 1}, {partition = "cpu", qos = "long", account = "cpu", time_limit = 60}, "gpu"},
        {"back to CPU nodes", {partition = "cpu"}, {partition = "x4", qos = "low", account = "gpu", time_limit = 60}, "cpu"},
        {"a kept account's to GPU nodes", {partition = "x4", shared = 1}, {partition = "cpu", qos = "long", account = "admin", time_limit = 60}, nil},
        {"an update of neither", {time_limit = 30}, {partition = "x8", qos = "low", account = "gpu", time_limit = 60, tres_per_node = "gres/gpu:h100:8"}, nil},
        {"from one GPU partition to another", {partition = "big,x4", shared = 1}, {partition = "x4", qos = "low", account = "gpu", time_limit = 60}, nil},
    }) do
        t = c[2]
        check("X17a " .. c[1], modify(t, c[3]), slurm.SUCCESS)
        check("X17a its account: " .. c[1], t.account, c[4])
    end
    rec = {partition = "x8", qos = "low", tres_per_node = "gres/gpu:h100:8"}
    t = {qos = "high"}
    check("X18 moved to high", modify(t, rec), slurm.SUCCESS)
    check("X18 takes the license", t.licenses, "high:1")
    rec = {partition = "x8", qos = "high", licenses = "high:1", tres_per_node = "gres/gpu:h100:8"}
    t = {licenses = ""}
    check("X19 its license taken off", modify(t, rec), slurm.SUCCESS)
    check("X19 put back", t.licenses, "high:1")
    t = {qos = "low"}
    check("X20 back to low", modify(t, rec), slurm.SUCCESS)
    check("X20 the license goes", t.licenses, "")
    rec = {partition = "big", qos = "lab", tres_per_node = "gres/gpu:h200:2"}
    check("X21 a 2-GPU lab job cannot move off its QoS's counts", modify({partition = "big", qos = "low"}, rec), slurm.ERROR)

    -- One ladder for both kinds of jobs: CPU-only ones by their time, GPU ones by name, and
    -- a license of each kind, so neither counts in the other's limit (tried on Slurm 26.05.6).
    PLUGIN = saved
    swap("local GPUS_PER_NODE%s*=%s*[^\n]*", "local GPUS_PER_NODE = { }")
    swap("local TIME_QOS%s*=%s*{.-\n}",
         'local TIME_QOS = { { "high", "1-00:00:00" }, { "medium", "7-00:00:00" }, { "low", "" } }')
    swap("local ACCOUNTS%s*=%s*{.-\n}", 'local ACCOUNTS = { ["cpu"] = "cpu", ["gpu"] = "gpu" }')
    swap("local QOS_LICENSES%s*=%s*{.-\n}", 'local QOS_LICENSES = { ["high"] = "high" }')
    swap("local CPU_JOB_LICENSE%s*=%s*[^\n]*", 'local CPU_JOB_LICENSE = "cpu"')
    swap("local QOS_TOLD%s*=%s*[^\n]*", 'local QOS_TOLD = { "low", "medium", "high", "lab" }')
    swap("local GPU_PARTITION_QOS%s*=%s*[^\n]*", 'local GPU_PARTITION_QOS = "low"')
    swap("local CORE_CPUS%s*=%s*%d+", "local CORE_CPUS = 2")
    swap("local PARTITION_CORES%s*=%s*{.-\n}",
         'local PARTITION_CORES = { ["cpu"] = { cpu_job_cpus = 188, cpu_jobs_cpus = 3760, restricted = false, core_cpus = 2 } }')
    with_site([[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "h100"
local GPU_TYPE_TO_PARTITION = { ["h100"] = { "x8" } }
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]])
    PARTS = {cpu = {allow_qos = "low,medium,high"}, x8 = {allow_qos = "low,high,urgent"}}
    for _, case in ipairs({
        {"4 tasks", {num_tasks = 4, min_cpus = 4}, "high", "cpu:8"},
        {"a task of 5 CPUs for 3 days", {cpus_per_task = 5, min_cpus = 5, time_limit = 3 * 1440}, "medium", "cpu:6"},
        {"30 days", {time_limit = 30 * 1440}, "low", "cpu:2"},
        {"4 tasks on each of 3 nodes", {ntasks_per_node = 4, min_nodes = 3, max_nodes = 3, min_cpus = 12}, "high", "cpu:24"},
        {"a task on each of 5 nodes", {min_nodes = 5, max_nodes = 5}, "high", "cpu:10"},
        {"--mincpus", {pn_min_cpus = 31}, "high", "cpu:32"},
        {"one task a core", {num_tasks = 3, ntasks_per_core = 1, min_cpus = 3}, "high", "cpu:6"},
        {"--overcommit", {num_tasks = 6, min_cpus = 1}, "high", "cpu:2"},
        {"--hint=nomultithread", {num_tasks = 4, cpus_per_task = 2, threads_per_core = 1, min_cpus = 8}, "high", "cpu:16"},
        {"two tasks a core", {num_tasks = 7, ntasks_per_core = 2, min_cpus = 7}, "high", "cpu:8"},
        {"--exclusive", {shared = 0}, "high", "cpu:188"},
        {"--exclusive on 2 to 4 nodes", {shared = 0, min_nodes = 2, max_nodes = 4}, "high", "cpu:752"},
        {"its own cpu license", {licenses = "cpu:1,matlab:2"}, "high", "matlab:2,cpu:2"},
        {"its own high license", {licenses = "high:1"}, "high", "cpu:2"},
    }) do
        t = case[2]
        check("X22 " .. case[1], submit(t), slurm.SUCCESS)
        check("X22 its QoS: " .. case[1], t.qos, case[3])
        check("X22 its licenses: " .. case[1], t.licenses, case[4])
    end
    t = {gres = "gpu:h100:8", qos = "high"}
    check("X23 a GPU job on high", submit(t), slurm.SUCCESS)
    check("X23 one license for it, none for its CPUs", t.licenses, "high:1")
    check("X24 a GPU job on medium", submit({gres = "gpu:h100:8", qos = "medium"}), slurm.ERROR)
    check("X24 told", logged("a GPU job in partition x8 runs on 'low' or 'high' %(the qos command lists yours%)"), true)
    t = {partition = "x8", num_tasks = 8}
    check("X25 a CPU job on GPU nodes", submit(t), slurm.SUCCESS)
    check("X25 no license", t.licenses, nil)
    check("X26 an old name", submit({num_tasks = 1, qos = "short"}), slurm.ERROR)
    check("X26 told those there are", logged("high up to 1%-00:00:00, medium up to 7%-00:00:00, low"), true)
    rec = {partition = "cpu", qos = "high", time_limit = 60, licenses = "cpu:8"}
    t = {time_limit = 3 * 1440}
    check("X27 more time", modify(t, rec), slurm.SUCCESS)
    check("X27 the tier that holds it", t.qos, "medium")
    check("X27 its CPUs' license as it was", t.licenses or rec.licenses, "cpu:8")
    t = {licenses = ""}
    check("X28 its license taken off", modify(t, rec), slurm.SUCCESS)
    check("X28 put back", t.licenses, "cpu:8")
    check("X29 more CPUs", modify({min_cpus = 64}, rec), slurm.ERROR)
    check("X29 told", logged("cannot be changed; submit it again"), true)
    check("X29 whole nodes", modify({shared = 0}, rec), slurm.ERROR)
    t = {partition = "x8", shared = 1}
    check("X30 onto GPU nodes", modify(t, rec), slurm.SUCCESS)
    check("X30 on the QoS CPU jobs have there, which preempts no GPU job", t.qos, "low")
    check("X30 its CPUs count no more", t.licenses, "")
    check("X31 onto GPU nodes on high", modify({partition = "x8", shared = 1, qos = "high"}, rec), slurm.ERROR)
    check("X32 submitted there on high", submit({partition = "x8", num_tasks = 1, qos = "high"}), slurm.ERROR)
    check("X33 from GPU nodes to the CPU ones", modify({partition = "cpu"}, {partition = "x8", qos = "low", time_limit = 60}), slurm.ERROR)
    check("X33 told", logged("Submit it again there instead"), true)
    t = {partition = "cpu,x8", num_tasks = 8}
    check("X34 either kind of nodes", submit(t), slurm.SUCCESS)
    check("X34 its CPUs count", t.licenses, "cpu:16")
    check("X34 its QoS", t.qos, "low")
    rec = {partition = "cpu", qos = "long", time_limit = 20 * 1440}
    check("X35 waiting on an old name, without the license", modify({time_limit = 60}, rec), slurm.SUCCESS)
    check("X35 to a QoS that counts its CPUs", modify({qos = "low"}, rec), slurm.ERROR)
    check("X35 told", logged("submitted before CPU jobs' CPUs were counted"), true)
    rec.qos = "medium"
    check("X35 by its time", modify({time_limit = 60}, rec), slurm.ERROR)
    rec = {partition = "cpu", qos = "medium", time_limit = 5 * 1440, licenses = "cpu:8", job_state = 1}
    t = {time_limit = 60}
    check("X36 a running job's time is cut", modify(t, rec), slurm.SUCCESS)
    check("X36 on the QoS it runs on", t.qos, nil)
    check("X36 its license left", t.licenses, nil)
    PARTS = {}
    -- A QoS of its own for CPU-only jobs on GPU nodes: theirs, by themselves, and nobody else's.
    swap("local GPU_PARTITION_CPU_QOS%s*=%s*[^\n]*", 'local GPU_PARTITION_CPU_QOS = "side"')
    with_site([[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "h100"
local GPU_TYPE_TO_PARTITION = { ["h100"] = { "x8" } }
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = false]])
    PARTS = {cpu = {allow_qos = "low,medium,high"}, x8 = {allow_qos = "side,low,high"}}
    t = {partition = "x8", num_tasks = 4}
    check("X30 a CPU job on GPU nodes", submit(t), slurm.SUCCESS)
    check("X30 gets their CPU jobs' QoS", t.qos, "side")
    t = {partition = "x8", num_tasks = 4, qos = "side"}
    check("X31 by name as well", submit(t), slurm.SUCCESS)
    check("X32 no other there", submit({partition = "x8", num_tasks = 4, qos = "low"}), slurm.ERROR)
    check("X32 told which", logged("they run on QoS 'side'"), true)
    t = {gres = "gpu:8"}
    check("X33 a GPU job", submit(t), slurm.SUCCESS)
    check("X33 keeps the partitions' QoS", t.qos, "low")
    check("X34 a GPU job naming it", submit({gres = "gpu:8", qos = "side"}), slurm.ERROR)
    check("X34 told whose it is", logged("which get it by themselves"), true)
    check("X35 a CPU job on CPU nodes naming it", submit({num_tasks = 4, qos = "side"}), slurm.ERROR)
    check("X36 a GPU job on a CPU tier", submit({gres = "gpu:8", qos = "medium"}), slurm.ERROR)
    check("X36 is not told of it", logged("'side'"), false)
    t = {partition = "x8", shared = 1}
    check("X37 a CPU job moved to GPU nodes", modify(t, {partition = "cpu", qos = "medium", account = "cpu", time_limit = 60}), slurm.SUCCESS)
    check("X37 takes it", t.qos, "side")
    PLUGIN = saved
end

print("== Y. each task's CPUs in whole cores; a GPU job's tasks their GPUs' CPUs ==")
-- Nodes of two threads a core where every task takes whole cores (CR_ONE_TASK_PER_CORE:
-- CORE_CPUS 2), GPU partitions with DefCpuPerGPU 12 (16 for the H200 one) and
-- DefMemPerCPU 9280 MiB. What Slurm 26.05 allocated there, measured: a 4-GPU job naming
-- no tasks 96 CPUs (DefCpuPerGPU in whole cores) and 870G; the same job with
-- --ntasks-per-node=4, -n 1, -n 2 or --gpus-per-task=1 -n 4 48 CPUs and 435G (in CPUs);
-- with --ntasks-per-gpu=1 4 CPUs; with --cpus-per-task=24 and 4 tasks 96 CPUs, 870G. A
-- CPU job of -n 1 2 CPUs and twice its memory per CPU, -c 3 4 CPUs.
do
    local saved = PLUGIN
    local function swap(pattern, line)
        local n
        PLUGIN, n = PLUGIN:gsub(pattern, function() return line end, 1)
        assert(n == 1, "no match for " .. pattern .. " in " .. plugin_path)
    end
    swap("local CORE_CPUS%s*=%s*[^\n]*", "local CORE_CPUS = 2")
    swap("local DEF_CPUS_PER_GPU%s*=%s*{.-\n}", 'local DEF_CPUS_PER_GPU = { ["x8"] = 12, ["x4"] = 12, ["big"] = 16 }')
    swap("local GPUS_PER_NODE%s*=%s*[^\n]*", "local GPUS_PER_NODE = { }")
    swap("local GPUS_PER_NODE_BY_PARTITION%s*=%s*{.-\n}",
         'local GPUS_PER_NODE_BY_PARTITION = { ["x8"] = { 8 }, ["x4"] = { 4 }, ["big"] = { 4, 8 } }')
    local SITE = [[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "h100"
local GPU_TYPE_TO_PARTITION = { ["h100"] = { "x8", "x4" }, ["h200"] = { "big" }, ["a10"] = { "plain" } }
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = true]]
    with_site(SITE)
    local batch = "#!/bin/sh\n"
    local DEF_MEM_PER_CPU = 9280
    -- What cons_tres allocates the job as it leaves the plugin: each task whole cores of
    -- its --cpus-per-task (one CPU unset), DefMemPerCPU for each CPU; and what the job asks
    -- for, the CPUs a QoS limit judges at submission (slurmctld computes min_cpus as tasks
    -- x --cpus-per-task when the plugin leaves it unset).
    local function allocation(d, tasks)
        local cpt = (d.cpus_per_task ~= nil and d.cpus_per_task ~= NO_VAL16) and d.cpus_per_task or 1
        local cpus = tasks * math.ceil(cpt / 2) * 2
        return cpus, cpus * DEF_MEM_PER_CPU
    end
    local function request(d, tasks)
        if d.min_cpus ~= nil and d.min_cpus ~= NO_VAL then return d.min_cpus end
        local cpt = (d.cpus_per_task ~= nil and d.cpus_per_task ~= NO_VAL16) and d.cpus_per_task or 1
        return tasks * cpt
    end
    local function gpu_job(name, d, tasks, cpus_per_gpu, gpus, cpt)
        d.script, d.environment = d.script or batch, d.environment or {}
        check(name .. ": accepted", submit(d), slurm.SUCCESS)
        check(name .. ": CPUs per task", d.cpus_per_task, cpt)
        local cpus, mem = allocation(d, tasks)
        check(name .. ": allocated CPUs", cpus, cpus_per_gpu * gpus)
        check(name .. ": allocated memory", mem, cpus_per_gpu * gpus * DEF_MEM_PER_CPU)
        check(name .. ": asked for what it is allocated", request(d, tasks), cpus)
        check(name .. ": srun reads each rank's CPUs", d.environment.SLURM_CPUS_PER_TASK, string.format("%d", cpt))
    end
    -- 24 CPUs a GPU: 12 cores of two threads.
    gpu_job("Y1 --ntasks-per-node=4", {gres = "gpu:h100:4", ntasks_per_node = 4}, 4, 24, 4, 24)
    gpu_job("Y2 two nodes of 8 tasks", {gres = "gpu:h100:8", ntasks_per_node = 8, min_nodes = 2}, 16, 24, 16, 24)
    gpu_job("Y3 -n 1", {gres = "gpu:h100:4", num_tasks = 1}, 1, 24, 4, 96)
    gpu_job("Y4 -n 2", {gres = "gpu:h100:4", num_tasks = 2}, 2, 24, 4, 48)
    gpu_job("Y5 --gpus-per-task=1 -n 4", {tres_per_task = "gres/gpu:h100=1", num_tasks = 4}, 4, 24, 4, 24)
    gpu_job("Y6 --ntasks-per-gpu=1", {gres = "gpu:h100:4", ntasks_per_tres = 1}, 4, 24, 4, 24)
    gpu_job("Y7 its own -c dropped", {gres = "gpu:h100:4", num_tasks = 4, cpus_per_task = 8, tres_per_task = "cpu=8",
                                      min_cpus = 32, pn_min_cpus = 8, bitflags = 32768}, 4, 24, 4, 24)
    gpu_job("Y8 the H200 partition's 16 a GPU", {gres = "gpu:h200:4", num_tasks = 4}, 4, 32, 4, 32)
    gpu_job("Y9 a --gpus total over two nodes", {tres_per_job = "gres/gpu:h100:16", min_nodes = 2, ntasks_per_node = 8},
            16, 24, 16, 24)
    -- Tasks that do not divide the GPUs: each its share, in whole cores, never more.
    t = {gres = "gpu:h100:4", num_tasks = 3, script = batch, environment = {}}
    check("Y10 3 tasks on 4 GPUs", submit(t), slurm.SUCCESS)
    check("Y10 32 CPUs each, 96 in all", t.cpus_per_task, 32)
    t = {gres = "gpu:h100:8", num_tasks = 5, script = batch, environment = {}}
    check("Y10 5 tasks on 8 GPUs", submit(t), slurm.SUCCESS)
    check("Y10 38 each: 190 of the 192", t.cpus_per_task, 38)
    -- A job naming no tasks is one task a node (Slurm alone gave two nodes other CPUs each),
    -- and a srun in it may lay out any tasks.
    t = {gres = "gpu:h100:4", script = batch, environment = {}, num_tasks = NO_VAL, ntasks_per_node = NO_VAL16}
    check("Y11 no tasks named", submit(t), slurm.SUCCESS)
    check("Y11 its GPUs' CPUs", t.cpus_per_task, 96)
    check("Y11 one task a node", t.ntasks_per_node, 1)
    check("Y11 srun told none", t.environment.SLURM_CPUS_PER_TASK, nil)
    -- sbatch -c writes the request into the environment, where srun reads it: both copies say
    -- what the job is given, or srun refuses to start ("set by two different environment
    -- variables SLURM_CPUS_PER_TASK=96 != SLURM_TRES_PER_TASK=cpu=56", 2026-12-16; with
    -- --cpus-per-gpu "mutually exclusive", 2026-12-26). The one is written here, the others
    -- cleared by the task prolog, which is told to (tests/slurm-lua/test_job_share.py).
    local function srun_reads(name, d, env, cpus)
        d.script, d.environment = batch, env
        check(name .. ": accepted", submit(d), slurm.SUCCESS)
        check(name .. ": the CPUs per task", d.environment.SLURM_CPUS_PER_TASK, cpus)
        check(name .. ": the prolog clears the rest", d.environment.CLUSTER_RANK_CPUS, "0")
        check(name .. ": no CPUs in the job's own copy", (d.tres_per_task or ""):find("cpu"), nil)
    end
    srun_reads("Y14 -n 1 -c 56", {gres = "gpu:h100:4", num_tasks = 1, cpus_per_task = 56, tres_per_task = "cpu=56"},
               {SLURM_CPUS_PER_TASK = "56", SLURM_TRES_PER_TASK = "cpu=56"}, "96")
    srun_reads("Y15 -c 8 without tasks: one a node", {gres = "gpu:h100:4", cpus_per_task = 8, tres_per_task = "cpu=8"},
               {SLURM_CPUS_PER_TASK = "8", SLURM_TRES_PER_TASK = "cpu=8"}, "96")
    srun_reads("Y16 the same over two nodes", {gres = "gpu:h100:8", min_nodes = 2, cpus_per_task = 8, tres_per_task = "cpu=8"},
               {SLURM_CPUS_PER_TASK = "8", SLURM_TRES_PER_TASK = "cpu=8"}, "192")
    srun_reads("Y17 submitted from inside a job of another size", {gres = "gpu:h100:4", num_tasks = 4},
               {SLURM_CPUS_PER_TASK = "8", SLURM_TRES_PER_TASK = "cpu=8"}, "24")
    srun_reads("Y18 a GPU a task beside it", {tres_per_task = "cpu=8,gres/gpu:h100=1", num_tasks = 4, cpus_per_task = 8},
               {SLURM_CPUS_PER_TASK = "8", SLURM_TRES_PER_TASK = "cpu=8,gres/gpu:h100=1"}, "24")
    srun_reads("Y19 CPUs a GPU and threads a core", {gres = "gpu:h100:4", num_tasks = 4, cpus_per_tres = "gres/gpu:8", threads_per_core = 1},
               {SLURM_CPUS_PER_GPU = "8", SLURM_THREADS_PER_CORE = "1"}, "24")
    srun_reads("Y19 threads a core, no tasks", {gres = "gpu:h100:4", threads_per_core = 1}, {SLURM_THREADS_PER_CORE = "1"}, nil)
    t = {partition = "cpu", script = batch, environment = {SLURM_CPUS_PER_TASK = "96", SLURM_TRES_PER_TASK = "cpu=96"}}
    check("Y20 a CPU job from inside a job", submit(t), slurm.SUCCESS)
    check("Y20 its own CPUs", t.environment.SLURM_TRES_PER_TASK, "cpu=" .. string.format("%d", t.cpus_per_task or 1))
    -- No batch script (srun, salloc): no environment to set.
    t = {gres = "gpu:h100:4", num_tasks = 4}
    check("Y12 an interactive job", submit(t), slurm.SUCCESS)
    check("Y12 sized the same", t.cpus_per_task, 24)
    check("Y12 no environment touched", t.environment, nil)
    -- A partition without DefCpuPerGPU: Slurm's own, as before.
    t = {gres = "gpu:a10:2", num_tasks = 2, script = batch, environment = {}}
    check("Y13 no DefCpuPerGPU", submit(t), slurm.SUCCESS)
    check("Y13 left alone", t.cpus_per_task, nil)
    -- Moved while it waits: only where its GPUs bring the same, as its size stays.
    t = {partition = "x8"}
    check("Y13 a move to a partition of the same defaults",
          modify(t, {partition = "x4", tres_per_node = "gres/gpu:h100:8"}), slurm.SUCCESS)
    t = {partition = "big"}
    check("Y13 to one of others", modify(t, {partition = "x4", tres_per_node = "gres/gpu:h100:8"}), slurm.ERROR)
    check("Y13 told why", logged("cannot move to partition 'big'.*its size was set when it was submitted"), true)
    check("Y13 root may", modify({partition = "big"}, {partition = "x4", tres_per_node = "gres/gpu:h100:8"}, 0), slurm.SUCCESS)
    -- Refused as at submission: it waited there with BadConstraints until it was cancelled.
    check("Y13 to one without GPUs", modify({partition = "cpu"}, {partition = "x4", tres_per_node = "gres/gpu:h100:4"}), slurm.ERROR)
    check("Y13 told it has none", logged("^Partition 'cpu' has no GPUs"), true)
    -- Offered several partitions of other defaults (the role refuses to route a type so).
    -- (each now one line, as swapped above)
    swap("local DEF_CPUS_PER_GPU%s*=%s*[^\n]*", 'local DEF_CPUS_PER_GPU = { ["x8"] = 10, ["x4"] = 12, ["big"] = 16 }')
    swap("local GPUS_PER_NODE_BY_PARTITION%s*=%s*[^\n]*", "local GPUS_PER_NODE_BY_PARTITION = { }")
    with_site(SITE)
    t = {gres = "gpu:h100:4", num_tasks = 4, script = batch, environment = {}}
    check("Y14 offered both H100 partitions", submit(t), slurm.ERROR)
    check("Y14 told to name one", logged("^Partitions 'x8,x4' bring a GPU different CPUs or memory.*name one"), true)
    t = {partition = "x8", gres = "gpu:h100:4", num_tasks = 4, script = batch, environment = {}}
    check("Y14 one named", submit(t), slurm.SUCCESS)
    check("Y14 its own default, 10 cores", t.cpus_per_task, 20)

    -- CPU jobs: each task's CPUs in whole cores, the request the allocation.
    local function cpu_job(name, d, tasks, cpt)
        check(name .. ": accepted", submit(d), slurm.SUCCESS)
        check(name .. ": CPUs per task", d.cpus_per_task, cpt)
        local alloc = allocation(d, tasks)
        check(name .. ": asked for what it is allocated", request(d, tasks), alloc)
    end
    t = {num_tasks = 256, min_cpus = 256}
    cpu_job("Y15 -n 256", t, 256, 2)
    check("Y15 512 CPUs: refused by a limit of 256 at submission", request(t, 256), 512)
    check("Y15 told why", logged("whole cores of 2 CPUs: 2 CPUs per task"), true)
    t = {}
    cpu_job("Y16 a plain job", t, 1, 2)
    check("Y16 no note", #LOG, 0)
    t = {num_tasks = 1, cpus_per_task = 3, tres_per_task = "cpu=3", pn_min_cpus = 3, min_cpus = 3}
    cpu_job("Y17 -c 3", t, 1, 4)
    check("Y17 its --tres-per-task too", t.tres_per_task, "cpu=4")
    check("Y17 its CPUs with it", t.min_cpus, 4)
    t = {num_tasks = 3, min_nodes = 1, overcommit = 1, min_cpus = 1}
    check("Y17 --overcommit", submit(t), slurm.SUCCESS)
    check("Y17 keeps its one CPU a node", t.min_cpus, 1)
    t = {ntasks_per_node = 4, min_nodes = 2, min_cpus = 8}
    check("Y17 --ntasks-per-node=4 -N 2", submit(t), slurm.SUCCESS)
    check("Y17 16 CPUs", t.min_cpus, 16)
    t = {num_tasks = 2, cpus_per_task = 4, min_cpus = 8}
    cpu_job("Y18 -c 4: whole cores already", t, 2, 4)
    check("Y18 its min_cpus kept", t.min_cpus, 8)
    check("Y18 no note", #LOG, 0)
    t = {num_tasks = 4, threads_per_core = 1, ntasks_per_core = 1, cpus_per_task = 3}
    check("Y19 --hint=nomultithread keeps its layout", submit(t), slurm.SUCCESS)
    check("Y19 its -c kept", t.cpus_per_task, 3)
    t = {num_tasks = 4, ntasks_per_core = 2}
    check("Y19 two tasks a core", submit(t), slurm.SUCCESS)
    check("Y19 left alone", t.cpus_per_task, nil)
    t = {num_tasks = 8}
    check("Y20 root's job too", submit_as_root(t), slurm.SUCCESS)
    check("Y20 whole cores", t.cpus_per_task, 2)
    t = {cpus_per_task = 5}
    check("Y21 an update of a CPU job's -c", modify(t, {partition = "cpu"}), slurm.SUCCESS)
    check("Y21 whole cores", t.cpus_per_task, 6)
    t = {time_limit = 60}
    check("Y21 an update without -c", modify(t, {partition = "cpu"}), slurm.SUCCESS)
    check("Y21 sets none", t.cpus_per_task, nil)
    -- GPU jobs that size themselves: a -c they give in whole cores, none set for them.
    with_site((SITE:gsub("GPU_JOBS_USE_DEFAULTS = true", "GPU_JOBS_USE_DEFAULTS = false")))
    t = {gres = "gpu:h100:4", num_tasks = 4, cpus_per_task = 3}
    check("Y22 a self-sized GPU job", submit(t), slurm.SUCCESS)
    check("Y22 its -c in whole cores", t.cpus_per_task, 4)
    t = {gres = "gpu:h100:4"}
    check("Y22 one naming none", submit(t), slurm.SUCCESS)
    check("Y22 keeps DefCpuPerGPU", t.cpus_per_task, nil)
    PLUGIN = saved
end

print("== Y'. one CPU a core: every GPU job left to each partition's own defaults ==")
-- One type on two partitions whose defaults differ. Slurm gives a job with --cpus-per-task
-- unset the DefCpuPerGPU and DefMemPerCPU of the partition it starts in (job_test.c
-- _set_gpu_defaults), whatever tasks it names, once its GPUs and tasks are asked for per
-- node; set at submit, every partition would give the least of them. The numbers are not
-- the policy's here: tests/slurm-lua/test_job_share.py works out what each brings.
do
    local saved = PLUGIN
    local function swap(pattern, line)
        local n
        PLUGIN, n = PLUGIN:gsub(pattern, function() return line end, 1)
        assert(n == 1, "no match for " .. pattern .. " in " .. plugin_path)
    end
    swap("local CORE_CPUS%s*=%s*[^\n]*", "local CORE_CPUS = 1")
    swap("local GPUS_PER_NODE%s*=%s*[^\n]*", "local GPUS_PER_NODE = { }")
    swap("local GPUS_PER_NODE_BY_PARTITION%s*=%s*{.-\n}", "local GPUS_PER_NODE_BY_PARTITION = { }")
    with_site([[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "h100"
local GPU_TYPE_TO_PARTITION = { ["h100"] = { "x8", "x4" } }
local STRICT_GPU_TYPE = true
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = true]])
    local batch = "#!/bin/sh\n"
    local function unset(v) return v == nil or v == NO_VAL16 or v == "" end
    -- WANT: gpus a node and tasks a node as Slurm is told them, and whether the task prolog
    -- is to share the CPUs out (rank).
    local function left(name, d, want)
        d.script, d.environment = batch, d.environment or {}
        check(name .. ": accepted", submit(d), slurm.SUCCESS)
        check(name .. ": both partitions", d.partition, "x8,x4")
        check(name .. ": no CPUs set", unset(d.cpus_per_task) and unset(d.cpus_per_tres), true)
        check(name .. ": nor memory", d.min_mem_per_cpu, nil)
        check(name .. ": GPUs a node", d.tres_per_node, want.gpus and "gres/gpu:h100:" .. want.gpus or nil)
        check(name .. ": in no other field", unset(d.tres_per_task) and (want.total ~= nil or unset(d.tres_per_job)), true)
        check(name .. ": in all", want.total and d.tres_per_job or nil, want.total and "gres/gpu:h100:" .. want.total or nil)
        check(name .. ": tasks a node", d.ntasks_per_node, want.tasks)
        check(name .. ": no tasks a GPU", unset(d.ntasks_per_tres), true)
        check(name .. ": told the prolog", d.environment.CLUSTER_RANK_CPUS, want.rank and "1" or "0")
    end
    left("Y'1 no tasks named", {gres = "gpu:h100:2"}, {gpus = 2, tasks = 1})
    left("Y'2 -n 1", {gres = "gpu:h100:1", num_tasks = 1}, {gpus = 1, tasks = 1})
    left("Y'3 two nodes, -n 2", {gres = "gpu:h100:4", num_tasks = 2, min_nodes = 2}, {gpus = 4, tasks = 1})
    left("Y'4 -n 4", {gres = "gpu:h100:4", num_tasks = 4}, {gpus = 4, tasks = 4, rank = true})
    left("Y'5 two nodes, -n 8", {gres = "gpu:h100:4", num_tasks = 8, min_nodes = 2}, {gpus = 4, tasks = 4, rank = true})
    left("Y'6 --gpus-per-task=2 -n 2", {tres_per_task = "gres/gpu:h100=2", num_tasks = 2, max_nodes = 1},
         {gpus = 4, tasks = 2, rank = true})
    left("Y'7 --gpus-per-task=1 --ntasks-per-node=4 -N 2",
         {tres_per_task = "gres/gpu:h100=1", ntasks_per_node = 4, min_nodes = 2}, {gpus = 4, tasks = 4, rank = true})
    left("Y'8 --gpus=8 -N 2 --ntasks-per-gpu=1", {tres_per_job = "gres/gpu:h100:8", min_nodes = 2, ntasks_per_tres = 1},
         {gpus = 4, tasks = 4, rank = true})
    left("Y'9 --gpus-per-socket=2 --ntasks-per-socket=2",
         {tres_per_socket = "gres/gpu:h100:2", ntasks_per_socket = 2, sockets_per_node = 2}, {tasks = 4, rank = true})
    left("Y'10 -c given and dropped", {gres = "gpu:h100:2", num_tasks = 1, cpus_per_task = 8, tres_per_task = "cpu=8",
                                       bitflags = 32768, environment = {SLURM_CPUS_PER_TASK = "8"}},
         {gpus = 2, tasks = 1, rank = true})
    left("Y'11 a -c inherited", {gres = "gpu:h100:1", environment = {SLURM_CPUS_PER_TASK = "4"}},
         {gpus = 1, tasks = 1, rank = true})
    left("Y'12 --cpus-per-gpu dropped", {gres = "gpu:h100:4", num_tasks = 4, cpus_per_tres = "gres/gpu:2"},
         {gpus = 4, tasks = 4, rank = true})
    -- A total whose nodes Slurm is to choose stays one: no rule on counts pins it to a node.
    left("Y'13 --gpus=8 -n 8", {tres_per_job = "gres/gpu:h100:8", num_tasks = 8}, {total = 8, rank = true})
    left("Y'14 --gpus=8 --ntasks-per-gpu=1", {tres_per_job = "gres/gpu:h100:8", ntasks_per_tres = 1}, {total = 8, rank = true})
    left("Y'15 --gpus-per-task=1 -n 8", {tres_per_task = "gres/gpu:h100=1", num_tasks = 8}, {total = 8, rank = true})
    -- No batch script: no environment to tell anything in.
    t = {gres = "gpu:h100:4", num_tasks = 4}
    check("Y'16 a session", submit(t), slurm.SUCCESS)
    check("Y'16 its CPUs left to the partition too", unset(t.cpus_per_task), true)
    check("Y'16 no environment made", t.environment, nil)
    -- root's total over nodes that do not divide it is Slurm's to place.
    t = {tres_per_job = "gres/gpu:h100:9", min_nodes = 2}
    check("Y'17 root's 9 GPUs on 2 nodes", submit_as_root(t), slurm.SUCCESS)
    check("Y'17 as asked", t.tres_per_job, "gres/gpu:h100:9")
    PLUGIN = saved
end

print("== Y''. one partition of one node, holding one GPU type or two ==")
-- Servers that are each a cluster of their own: `batch` over the one node, sessions allowed,
-- any GPU count, untyped requests let through where nothing is known of them.
do
    local saved, n = PLUGIN, nil
    PLUGIN, n = PLUGIN:gsub("local GPUS_PER_NODE%s*=%s*[^\n]*", "local GPUS_PER_NODE = { }", 1)
    assert(n == 1, "no GPUS_PER_NODE in " .. plugin_path)
    local function server(types, default)
        with_site(string.format([[
local CPU_PARTITIONS        = "batch"
local DEFAULT_GPU_TYPE      = "%s"
local GPU_TYPE_TO_PARTITION = { %s }
local STRICT_GPU_TYPE = false
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = true]], default, types))
    end
    local BATCH = {batch = {flag_default = 1}}
    local function submit_there(d, uid) LOG = {} return slurm_job_submit(as_slurm(d), BATCH, uid or 1000) end
    -- A batch job, a session of srun's (one task) and one of salloc's (none named).
    local function forms(gres, partition)
        return {
            sbatch = {gres = gres, partition = partition, script = "#!/bin/sh\n", environment = {}},
            srun = {gres = gres, partition = partition, num_tasks = 1},
            salloc = {gres = gres, partition = partition},
        }
    end
    -- pairs() gives the types in any order: a fresh plugin each time.
    for round = 1, 8 do
        server('["a40"] = { "batch" }, ["a100"] = { "batch" }', "")
        for _, partition in ipairs({"batch", ""}) do
            partition = partition ~= "" and partition or nil
            local at = string.format("Y''1 round %d, -p %s, ", round, tostring(partition))
            for form, d in pairs(forms("gpu:2", partition)) do
                check(at .. form .. " untyped", submit_there(d), slurm.ERROR)
                check(at .. form .. " told the types",
                      logged("^Partition 'batch' holds different GPU types %(a100, a40%): name the type with %-%-gres=gpu:<type>:2%.$"), true)
            end
            -- The GPU diagnostics as srun sends them over both models (gpu_diag_idle
            -- diag_args): root, exclusive, every GPU with its type (2026-12-26: refused).
            local function diagnosis(gres)
                return {gres = gres, partition = partition, min_nodes = 1, num_tasks = 1, shared = 0,
                        reservation = "gpu-diag-n1", name = "gpu-diag"}
            end
            local d = diagnosis("gpu:a40:4,gpu:a100:4")
            check(at .. "root's diagnosis of both", submit_there(d, 0), slurm.SUCCESS)
            check(at .. "each type's count kept", d.tres_per_node, "gres/gpu:a40:4,gres/gpu:a100:4")
            check(at .. "no CPUs of its own", d.cpus_per_task, nil)
            check(at .. "a type the partition lacks", submit_there(diagnosis("gpu:a40:4,gpu:h9:4"), 0), slurm.ERROR)
            check(at .. "one type twice", submit_there(diagnosis("gpu:a40:2,gpu:a40:2"), 0), slurm.ERROR)
            check(at .. "a user's", submit_there(diagnosis("gpu:a40:4,gpu:a100:4")), slurm.ERROR)
            for _, gtype in ipairs({"a40", "a100"}) do
                for form, d in pairs(forms("gpu:" .. gtype .. ":3", partition)) do
                    check(at .. form .. " " .. gtype, submit_there(d), slurm.SUCCESS)
                    check(at .. form .. " " .. gtype .. " kept", d.tres_per_node, "gres/gpu:" .. gtype .. ":3")
                    check(at .. form .. " " .. gtype .. " in batch", d.partition, "batch")
                end
            end
        end
    end
    check("Y''2 root's untyped too", submit_there({gres = "gpu:1"}, 0), slurm.ERROR)
    check("Y''2 an unknown type", submit_there({gres = "gpu:h100:1"}), slurm.ERROR)
    check("Y''2 two types in one job", submit_there({gres = "gpu:a40:1,gpu:a100:1"}), slurm.ERROR)
    t = {gres = "gpu:a40:2", tres_per_task = "gres/gpu:1", num_tasks = 2}
    check("Y''2 an untyped GPU beside a typed one", submit_there(t), slurm.SUCCESS)
    check("Y''2 none untyped left", t.tres_per_node .. t.tres_per_task, "gres/gpu:a40:2")
    t = {num_tasks = 1}
    check("Y''2 a CPU job", submit_there(t), slurm.SUCCESS)
    check("Y''2 in batch", t.partition, "batch")
    for _, uid in ipairs({0, 1000}) do
        check("Y''3 an update to untyped GPUs",
              modify({gres = "gpu:2"}, {partition = "batch", tres_per_node = "gres/gpu:a40:2"}, uid), slurm.ERROR)
        check("Y''3 told the types", logged("holds different GPU types %(a100, a40%)"), true)
    end
    -- One type, its default: as ever.
    server('["a40"] = { "batch" }', "a40")
    for _, partition in ipairs({"batch", ""}) do
        for form, d in pairs(forms("gpu:2", partition ~= "" and partition or nil)) do
            check("Y''4 one type, " .. form, submit_there(d), slurm.SUCCESS)
            check("Y''4 stamped", d.tres_per_node, "gres/gpu:a40:2")
        end
    end
    -- A type of its own partition beside a shared one: the partition named says which.
    server('["a40"] = { "batch" }, ["a100"] = { "batch", "own" }', "")
    t = {gres = "gpu:1", partition = "own"}
    check("Y''5 the partition of one type", submit_there(t), slurm.SUCCESS)
    check("Y''5 pins it", t.tres_per_node, "gres/gpu:a100:1")
    check("Y''5 both named", submit_there({gres = "gpu:1", partition = "batch,own"}), slurm.ERROR)
    PLUGIN = saved
end

print("== Z. refused with the reason where Slurm would refuse without one ==")
-- Live dry runs on a cluster of this shape (Slurm 26.05.6): a CPU partition, half- and
-- whole-node H100 partitions and an H200 one on nodes of 2 x 56 cores, two threads each,
-- 8 kept for the system (CoreSpecCount) and 12 for each of their 8 GPUs
-- (RestrictedCoresPerGPU): a CPU-only job there gets at most 8 cores, 16 CPUs.
do
    local saved = PLUGIN
    local function swap(pattern, line)
        local n
        PLUGIN, n = PLUGIN:gsub(pattern, function() return line end, 1)
        assert(n == 1, "no match for " .. pattern .. " in " .. plugin_path)
    end
    swap("local CORE_CPUS%s*=%s*[^\n]*", "local CORE_CPUS = 2")
    swap("local GPUS_PER_NODE%s*=%s*[^\n]*", "local GPUS_PER_NODE = { }")
    swap("local GPUS_PER_NODE_BY_PARTITION%s*=%s*{.-\n}",
         'local GPUS_PER_NODE_BY_PARTITION = { ["x8"] = { 8 }, ["x4"] = { 4 }, ["big"] = { 4, 8 } }')
    swap("local PARTITION_CORES%s*=%s*{.-\n}", "local PARTITION_CORES = { " ..
         '["cpu"] = { cpu_job_cpus = 120, cpu_jobs_cpus = 2400, restricted = false }, ' ..
         '["x8"] = { cpu_job_cpus = 16, cpu_jobs_cpus = 32, restricted = true }, ["x4"] = { cpu_job_cpus = 16, cpu_jobs_cpus = 80, restricted = true }, ' ..
         '["big"] = { cpu_job_cpus = 16, cpu_jobs_cpus = 16, restricted = true } }')
    swap("local ACCOUNTS%s*=%s*{.-\n}", 'local ACCOUNTS = { ["cpu"] = "cpu", ["gpu"] = "gpu" }')
    swap("local ACCOUNTS_KEPT%s*=%s*[^\n]*", 'local ACCOUNTS_KEPT = { "admin" }')
    swap("local TIME_QOS%s*=%s*{.-\n}",
         'local TIME_QOS = { { "short", "1-00:00:00" }, { "medium", "7-00:00:00" }, { "long", "" } }')
    swap("local GPU_PARTITION_QOS%s*=%s*[^\n]*", 'local GPU_PARTITION_QOS = "low"')
    local SITE = [[
local CPU_PARTITIONS        = "cpu"
local DEFAULT_GPU_TYPE      = "h100"
local GPU_TYPE_TO_PARTITION = { ["h100"] = { "x8", "x4" }, ["h200"] = { "big" } }
local STRICT_GPU_TYPE = false
local FORCE_GPU_PARTITION = false
local GPU_JOBS_USE_DEFAULTS = true]]
    with_site(SITE)

    -- 1. GPUs on a partition without any: Slurm said only "Invalid qos specification".
    t = {partition = "cpu", gres = "gpu:4"}
    check("Z1 GPUs on the CPU partition", submit(t), slurm.ERROR)
    check("Z1 told it has no GPUs", logged("^Partition 'cpu' has no GPUs"), true)
    check("Z1 and where they are", logged("big, x4, x8"), true)
    check("Z1 typed too", submit({partition = "cpu", gres = "gpu:h100:4"}), slurm.ERROR)
    check("Z1 a GPU partition beside it is no refusal", submit({partition = "cpu,x4", gres = "gpu:h100:4"}), slurm.SUCCESS)

    -- 2. A CPU-only job naming a QoS its account (the policy's) does not hold.
    t = {num_tasks = 2, qos = "high"}
    check("Z2 a CPU job on a GPU team's QoS", submit(t), slurm.ERROR)
    check("Z2 told the QoS by time", logged("^QoS 'high' is not for CPU%-only jobs.*short up to 1%-00:00:00, medium up to 7%-00:00:00, long"), true)
    check("Z2 a time tier named is fine", submit({num_tasks = 2, qos = "medium"}), slurm.SUCCESS)
    check("Z2 on GPU nodes", submit({partition = "x4", num_tasks = 2, qos = "short"}), slurm.ERROR)
    check("Z2 told their QoS", logged("on GPU nodes: they run on QoS 'low'"), true)
    check("Z2 their own QoS named", submit({partition = "x4", num_tasks = 2, qos = "low"}), slurm.SUCCESS)
    check("Z2 a kept account keeps its QoS", submit({num_tasks = 2, qos = "high", account = "admin"}), slurm.SUCCESS)
    check("Z2 root's job is Slurm's to judge", submit_as_root({num_tasks = 2, qos = "high"}), slurm.SUCCESS)
    check("Z2 a GPU job on a time tier", submit({gres = "gpu:h100:4", qos = "short"}), slurm.ERROR)
    check("Z2 told it is for CPU-only jobs", logged("^QoS 'short' is for CPU%-only jobs"), true)
    check("Z2 a GPU job on a team QoS", submit({gres = "gpu:h100:4", qos = "high"}), slurm.SUCCESS)
    check("Z2 an update to a QoS the account lacks",
          modify({qos = "high"}, {partition = "cpu", account = "cpu", qos = "short"}), slurm.ERROR)
    check("Z2 an update to another tier", modify({qos = "long"}, {partition = "cpu", account = "cpu", qos = "short"}),
          slurm.SUCCESS)

    -- 3. More CPUs on a node than its cores give a job without GPUs.
    check("Z3 -c 16 on GPU nodes", submit({partition = "x4", cpus_per_task = 16}), slurm.SUCCESS)
    check("Z3 -c 17 is 18 in whole cores", submit({partition = "x4", cpus_per_task = 17}), slurm.ERROR)
    check("Z3 told the limit", logged("^A CPU%-only job gets at most 16 CPUs on one node of partition 'x4'.*asks for 18"), true)
    check("Z3 per node", submit({partition = "x4", ntasks_per_node = 9}), slurm.ERROR)
    check("Z3 -n on one node", submit({partition = "x4", num_tasks = 9, max_nodes = 1}), slurm.ERROR)
    check("Z3 -n over nodes may spread", submit({partition = "x4", num_tasks = 9}), slurm.SUCCESS)
    check("Z3 -n over all its nodes", submit({partition = "x4", num_tasks = 40}), slurm.SUCCESS)
    check("Z3 -n past all its nodes", submit({partition = "x4", num_tasks = 41}), slurm.ERROR)
    check("Z3 told the limit of all", logged("^CPU%-only jobs get at most 80 CPUs of partition 'x4' together.*asks for 82"), true)
    check("Z3 tasks that share CPUs (-O)", submit({partition = "x4", num_tasks = 41, min_cpus = 1}), slurm.SUCCESS)
    check("Z3 --mincpus", submit({partition = "x4", pn_min_cpus = 20}), slurm.ERROR)
    check("Z3 the CPU partition's own", submit({cpus_per_task = 120}), slurm.SUCCESS)
    check("Z3 beyond it", submit({cpus_per_task = 122}), slurm.ERROR)
    check("Z3 the largest of several", submit({partition = "cpu,x4", cpus_per_task = 64}), slurm.SUCCESS)
    check("Z3 a partition of unknown shape", submit({partition = "other", cpus_per_task = 500}), slurm.SUCCESS)

    -- 4. Notes reach the user only with a job the policy accepts, and say so.
    t = {gres = "gpu:4", partition = "x8"}
    check("Z4 an untyped job refused later in the policy", submit({gres = "gpu:3", cpus_per_task = 4}), slurm.ERROR)
    check("Z4 shows only its refusal", logged("defaulting to"), false)
    check("Z4 one line", #LOG, 1)
    t = {gres = "gpu:4", cpus_per_task = 8}
    check("Z4 an accepted one", submit(t), slurm.SUCCESS)
    check("Z4 its notes", logged("^Note, no refusal: GPU type unspecified; defaulting to h100"), true)
    check("Z4 and what it ignored", logged("^Note, no refusal: GPU jobs take CPUs"), true)

    -- 5. Partitions of different types, untyped, without STRICT_GPU_TYPE.
    t = {partition = "x4,big", gres = "gpu:4"}
    check("Z5 two types, no type named", submit(t), slurm.ERROR)
    check("Z5 told to name one", logged("^Partitions 'x4,big' hold different GPU types %(h100, h200%): name the type with %-%-gres=gpu:<type>:4"), true)
    t = {partition = "x4,big", gres = "gpu:h200:4"}
    check("Z5 the type named", submit(t), slurm.SUCCESS)
    t = {partition = "x4,x8", gres = "gpu:4"}
    check("Z5 one type over two partitions: judged by their counts alone", submit(t), slurm.ERROR)
    check("Z5 not by types", logged("different GPU types"), false)
    check("Z5 typed", t.tres_per_node, "gres/gpu:h100:4")

    -- 6. --gpus-per-socket on nodes keeping cores for their GPUs.
    t = {partition = "x4", tres_per_socket = "gres/gpu:h100:2", sockets_per_node = 2}
    check("Z6 two a socket on two sockets", submit(t), slurm.ERROR)
    check("Z6 told to ask per node", logged("^%-%-gpus%-per%-socket is not taken on partition 'x4'.*%-%-gres=gpu:<type>:N"), true)
    swap("local PARTITION_CORES%s*=%s*[^\n]*", "local PARTITION_CORES = { }")
    with_site(SITE)
    t = {partition = "x4", tres_per_socket = "gres/gpu:h100:2", sockets_per_node = 2}
    check("Z6 elsewhere left to Slurm", submit(t), slurm.SUCCESS)
    PLUGIN = saved
end

print(string.format("\n%s: %d passed, %d failed", plugin_path, pass, fail))
os.exit(fail == 0 and 0 or 1)
