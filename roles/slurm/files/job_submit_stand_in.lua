-- What slurmctld gives a submit policy, for a run outside it: the check of a script before
-- it is installed (job_submit_try.lua) and the role's tests (tests/job_submit_test.lua).

-- The constants and functions it reads (src/lua/slurm_lua.c); SAID gets each message to the
-- user, FAILED each error for slurmctld's log.
local function slurm_table(said, failed)
    local function to(what)
        return function(fmt, ...)
            local ok, text = pcall(string.format, fmt, ...)
            what(ok and text or fmt)
        end
    end
    local function nowhere() end
    return {
        SUCCESS = 0, ERROR = -1, FAILURE = -1,
        NO_VAL = 4294967294, NO_VAL16 = 65534, NO_VAL8 = 254,
        INFINITE = 4294967295, INFINITE16 = 65535, INFINITE8 = 255,
        log_user = to(said), log_error = to(failed),
        log_info = nowhere, log_verbose = nowhere, log_debug = nowhere,
    }
end

-- D, a table of fields, as the job_desc or job_rec slurmctld hands over
-- (job_submit_lua.c). "gres" is no field of its own: it reads tres_per_node, and a write
-- puts "gres/" before each token (gres_prepend_tres_type, src/interfaces/gres.c); given in
-- D it goes after a tres_per_node there, the order sbatch builds (--gpus-per-node, then
-- --gres; slurm_opt.c). A field is set by luaL_checkstring or luaL_checknumber: nil ends
-- the hook with an error, and the job is refused.
local function slurm_job(d)
    if getmetatable(d) ~= nil then return d end
    local function prepend_gres(v)
        return (("gres/" .. v):gsub(",", ",gres/"):gsub("gres/gres/", "gres/"))
    end
    local store = {}
    for k, v in pairs(d) do store[k] = v end
    for k in pairs(store) do d[k] = nil end
    if store.gres ~= nil then
        local before = store.tres_per_node
        store.tres_per_node = (before and (before .. ",") or "") .. prepend_gres(store.gres)
        store.gres = nil
    end
    return setmetatable(d, {
        __index = function(_, k) return store[k == "gres" and "tres_per_node" or k] end,
        __newindex = function(_, k, v)
            if v == nil then
                error("nil written to " .. tostring(k) .. ": slurmctld takes a string or a number", 2)
            end
            if k == "gres" then k, v = "tres_per_node", v ~= "" and prepend_gres(v) or nil end
            store[k] = v
        end,
    })
end
