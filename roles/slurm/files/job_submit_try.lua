-- Before the role's script replaces the one in place (tasks/job_submit.yml, validate): it is
-- loaded as slurmctld loads it, then given the ways people submit and change jobs. What the
-- policy refuses is the site's business; a hook that ends with an error of its own refuses
-- the job of everyone who submits that way, and the script is not installed. Runs after
-- job_submit_stand_in.lua, in one chunk; arg[0] is the script.
local failed = {}
slurm = slurm_table(function() end, function(text) failed[#failed + 1] = text end)

-- Its body (src/lua/slurm_lua.c slurm_lua_loadscript, the same in 26.05 and 26.11), which
-- must end well and return nothing or 0, then the two functions slurmctld asks for.
local got = dofile(arg[0])
assert(got == nil or got == 0, "it returned " .. tostring(got) .. " on load")
for _, name in ipairs({"slurm_job_submit", "slurm_job_modify"}) do
    assert(type(_G[name]) == "function", "it has no function " .. name)
end

-- The site's own names, from the script's [1] block: every partition, GPU type and QoS it
-- knows, and each option left out (false).
local partitions, types, qoses = {false}, {}, {false}
do
    local script = assert(io.open(arg[0]))
    local site = script:read("*a"):match("%-%- %[1%] Site configuration.-(local .-)\n%-%- Derived once at load")
    script:close()
    if site ~= nil then
        local routes, cores, tiers, counts, told = assert(load(site ..
            "\nreturn GPU_TYPE_TO_PARTITION, PARTITION_CORES, TIME_QOS, GPUS_PER_NODE_BY_QOS, QOS_TOLD"))()
        local seen = {}
        local function add(list, name)
            if name ~= nil and not seen[name] then seen[name], list[#list + 1] = true, name end
        end
        for gtype, parts in pairs(routes) do
            types[#types + 1] = gtype
            for _, part in ipairs(parts) do add(partitions, part) end
        end
        for part in pairs(cores) do add(partitions, part) end
        for _, tier in ipairs(tiers) do add(qoses, tier[1]) end
        for qos in pairs(counts) do add(qoses, qos) end
        for _, qos in ipairs(told) do add(qoses, qos) end
    end
end

-- What a job asks for, as the option that says it.
local asks = {
    ["no GPU"] = {},
    ["-n 1"] = {num_tasks = 1},
    ["-n 1 -c 4"] = {num_tasks = 1, cpus_per_task = 4},
    ["--mem=4G"] = {min_mem_per_node = 4096},
    ["--gres=gpu:1"] = {tres_per_node = "gres/gpu:1"},
    ["--gpus=1"] = {tres_per_job = "gres/gpu:1"},
    ["--gres=gpu:3"] = {tres_per_node = "gres/gpu:3"},
}
for _, gtype in ipairs(types) do
    local gpu = "gres/gpu:" .. gtype .. ":"
    asks["--gres=gpu:" .. gtype .. ":1"] = {tres_per_node = gpu .. "1"}
    asks["--gres=gpu:" .. gtype .. ":4 -N 2"] = {tres_per_node = gpu .. "4", min_nodes = 2, max_nodes = 2}
    asks["--gpus=" .. gtype .. ":2"] = {tres_per_job = gpu .. "2"}
    asks["-n 2 --gpus-per-task=" .. gtype .. ":1"] = {tres_per_task = gpu .. "1", num_tasks = 2}
end

local PARTS = {}
for i, name in ipairs(partitions) do
    if name then PARTS[name] = {name = name, flag_default = i == 2 and 1 or 0} end
end
local tries, broken = 0, {}
local function try(how, hook, ...)
    failed = {}
    tries = tries + 1
    local ok, rc = pcall(hook, ...)
    if not ok or type(rc) ~= "number" then failed[#failed + 1] = tostring(rc) end
    if #failed > 0 then broken[#broken + 1] = how .. ": " .. failed[1] end
end
local function job(...)
    local out = {user_name = "someone", user_id = 1000}
    for _, fields in ipairs({...}) do
        for k, v in pairs(fields) do out[k] = v or nil end
    end
    return slurm_job(out)
end

for how, ask in pairs(asks) do
    for _, partition in ipairs(partitions) do
        for _, qos in ipairs(qoses) do
            for _, account in ipairs({false, "someones"}) do
                for _, minutes in ipairs({false, 60}) do
                    local given = {partition = partition, qos = qos, account = account, time_limit = minutes}
                    local said = how .. (partition and " -p " .. partition or "") .. (qos and " -q " .. qos or "") ..
                                 (account and " -A" or "") .. (minutes and " -t 60" or "")
                    try("sbatch " .. said, slurm_job_submit, job(ask, given, {script = "#!/bin/sh\n", environment = {}}), PARTS, 1000)
                    try("srun " .. said, slurm_job_submit, job(ask, given), PARTS, 1000)
                    try("root's " .. said, slurm_job_submit, job(ask, given), PARTS, 0)
                    -- The job as it waits, then each thing a user changes about it.
                    local waits = {partition = partition or partitions[2] or "", qos = qos or "", account = account or "",
                                   time_limit = minutes or 1440, job_state = 0}
                    for change, fields in pairs({
                        TimeLimit = {time_limit = 30}, QOS = {qos = qoses[#qoses] or "x"}, Account = {account = "others"},
                        Partition = {partition = partitions[#partitions] or "x"}, TresPerNode = {tres_per_node = "gres/gpu:2"},
                    }) do
                        try("scontrol update " .. change .. " of " .. said, slurm_job_modify, job(fields), job(ask, waits), {}, 1000)
                    end
                end
            end
        end
    end
end
if #broken > 0 then
    table.sort(broken)
    io.stderr:write(string.format("%d of %d ways to submit or change a job end in an error of the script, first:\n  %s\n",
                                  #broken, tries, table.concat(broken, "\n  ", 1, math.min(#broken, 5))))
    os.exit(1)
end
os.exit(0)
