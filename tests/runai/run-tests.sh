#!/usr/bin/env bash
# Offline tests for roles/runai: fake helm/kubectl, no cluster needed. The Python suites
# here run separately (scripts/check.sh, or python3 -m unittest in this directory).
# Needs ansible-playbook and python3. Run from anywhere: bash tests/runai/run-tests.sh
set -uo pipefail
HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT="$(cd "$HERE/../.." && pwd)"
export RUNAI_TEST_BIN="$HERE/bin"
# Where the platform gate stops the role, its plays say nothing of the role's logic.
why="$(python3 "$ROOT/tests/lib/controller_platform.py" refusal runai)" || exit 1
[ -z "$why" ] || { echo "skip - $why"; exit 0; }
# The plays' stand-in facts: this host's platform (tests/lib/controller_platform.py).
RUNAI_TEST_FACTS="$(python3 "$ROOT/tests/lib/controller_platform.py")"; export RUNAI_TEST_FACTS
export ANSIBLE_ROLES_PATH="$ROOT/roles"
export ANSIBLE_CONFIG="$ROOT/ansible.cfg"
export ANSIBLE_LOCALHOST_WARNING=False ANSIBLE_INVENTORY_UNPARSED_WARNING=False
# Test runs leave no ARA record and share no cached facts (scripts/deepops/unrecorded.py):
# no callback plugins, a fact cache of their own.
# Every case makes its own state directory with mktemp: all of them under one, which
# goes at exit (thousands had stayed in /tmp, 2026-12-06).
TMPDIR="$(mktemp -d)"; export TMPDIR
trap 'rm -rf "${TMPDIR}"' EXIT
ANSIBLE_CALLBACK_PLUGINS="$(mktemp -d)"; export ANSIBLE_CALLBACK_PLUGINS
ANSIBLE_CACHE_PLUGIN_CONNECTION="$(mktemp -d)"; export ANSIBLE_CACHE_PLUGIN_CONNECTION
fail=0
pass() { echo "ok   - $1"; }
# A failed case shows the run it judged: a failure once read only "FAIL - <case>" for
# every case after one (2026-11-24), and nothing said why.
bad()  {
    echo "FAIL - $1"
    [ -n "${out:-}" ] && printf '%s\n' "$out" | grep -E 'fatal:|FAILED!|ERROR|msg:' | head -20 | sed 's/^/       /'
    fail=1
}

run() {  # run <label> <extra ansible args...>; sets $out, $rc; fresh state per call unless STATE is set
  shift  # the label names the case where it is called
  : "${STATE:=$(mktemp -d)}"; export FAKE_STATE="$STATE"
  out="$(ansible-playbook -i localhost, "$HERE/site.yml" "$@" 2>&1)"; rc=$?
}
changed() { echo "$out" | awk '/PLAY RECAP/{f=1} f && /localhost/' | grep -o 'changed=[0-9]*' | cut -d= -f2; }

# 1. off by default: nothing is installed
STATE=""; run off
[ $rc -eq 0 ] && [ ! -s "$STATE/calls.log" ] && grep -q "runai_mode is off" <<<"$out" && pass "off is a no-op" || bad "off is a no-op"
unset STATE

# 2. bad mode is refused
STATE=""; run badmode -e runai_mode=bogus
[ $rc -ne 0 ] && pass "unknown mode refused" || bad "unknown mode refused"
unset STATE

# 3. kai installs, is pinned, and a rerun changes nothing
STATE=""; run kai1 -e runai_mode=kai
r1=$rc
# The pin is the role's own default, read here so a bump needs no second edit.
KAI_PIN="$(sed -n 's/^runai_kai_chart_version: "\(.*\)"$/\1/p' "$ROOT/roles/runai/defaults/main.yml")"
grep -q -- "--version $KAI_PIN" "$STATE/calls.log" && grep -q "oci://ghcr.io/kai-scheduler/kai-scheduler/kai-scheduler" "$STATE/calls.log" && pass "kai chart pinned to $KAI_PIN" || bad "kai chart pinned"
run kai2 -e runai_mode=kai
[ $r1 -eq 0 ] && [ $rc -eq 0 ] && pass "kai converges" || bad "kai converges (rc=$r1/$rc)"
n="$(grep -c '^upgrade' "$STATE/calls.log")"; [ "$n" = "1" ] && pass "kai rerun does not upgrade again (upgrades=$n)" || bad "kai rerun idempotent (upgrades=$n)"
# 3b. fractioning is off unless asked: default sharing mode, no subchart
python3 - "$STATE" <<'P' && pass "kai default keeps gpu-fractioning off" || bad "kai default values"
import json,sys
v=json.load(open(sys.argv[1]+"/releases.json"))["kai-scheduler/kai-scheduler"]["values"]
assert v["global"]["gpuSharingMode"]=="NonMemoryEnforced" and v["global"]["nvFractions"]["set"] is False, v
P
unset STATE

# 4. kai refuses to run beside the Run:ai cluster chart (two KAIs)
FAKE_STATE="$(mktemp -d)"; export FAKE_STATE; echo '{"runai/runai-cluster":{"ns":"runai","chart":"runai-cluster-3.0.20","values":{}}}' > "$FAKE_STATE/releases.json"
STATE="$FAKE_STATE"; run two -e runai_mode=kai
[ $rc -ne 0 ] && grep -q "ships its own KAI" <<<"$out" && pass "kai refused beside runai-cluster" || bad "two-KAI guard (kai)"
unset STATE

# 5. platform refuses when standalone KAI is present
FAKE_STATE="$(mktemp -d)"; export FAKE_STATE; echo '{"kai-scheduler/kai-scheduler":{"ns":"kai-scheduler","chart":"kai-scheduler-v0.18.5","values":{}}}' > "$FAKE_STATE/releases.json"
STATE="$FAKE_STATE"; run two2 -e runai_mode=platform -e runai_platform_domain=runai.lab.test -e 'runai_platform_admin_password=Passw0rd!x'
[ $rc -ne 0 ] && grep -q "standalone KAI" <<<"$out" && pass "platform refused beside standalone KAI" || bad "two-KAI guard (platform)"
unset STATE

# 6. no GPUs: refused with a pointer
STATE=""; FAKE_GPUS=0 run nogpu -e runai_mode=kai
[ $rc -ne 0 ] && grep -q "No node advertises nvidia.com/gpu" <<<"$out" && pass "no GPUs refused" || bad "no GPUs refused"
unset STATE

# 7. fractioning refused on the default driver, and on an old operator
STATE=""; FAKE_DRIVER_MAJOR=580 run frac -e runai_mode=kai -e runai_kai_gpu_fractioning=true
[ $rc -ne 0 ] && grep -q "GPU Operator" <<<"$out" && pass "fractioning refused without GPU Operator v26.7.1" || bad "fractioning operator guard"
unset STATE
FAKE_STATE="$(mktemp -d)"; export FAKE_STATE; echo '{"gpu-operator/nvidia-gpu-operator":{"ns":"gpu-operator","chart":"gpu-operator-v26.7.1","values":{}}}' > "$FAKE_STATE/releases.json"
STATE="$FAKE_STATE"; FAKE_DRIVER_MAJOR=580 run frac2 -e runai_mode=kai -e runai_kai_gpu_fractioning=true
[ $rc -ne 0 ] && grep -q "r615" <<<"$out" && pass "fractioning refused on driver r580" || bad "fractioning driver guard"
FAKE_DRIVER_MAJOR=615 run frac3 -e runai_mode=kai -e runai_kai_gpu_fractioning=true
[ $rc -eq 0 ] && pass "fractioning accepted with v26.7.1 + r615" || bad "fractioning accepted ($rc)"
python3 - "$STATE" <<'P' && pass "fractioning sets NvFractions" || bad "fractioning values"
import json,sys
v=json.load(open(sys.argv[1]+"/releases.json"))["kai-scheduler/kai-scheduler"]["values"]
assert v["global"]["gpuSharingMode"]=="NvFractions" and v["global"]["nvFractions"]["set"] is True, v
P
unset STATE

# 8. uninstall removes every release it owns
STATE=""; run u1 -e runai_mode=kai
run u2 -e runai_state=absent
python3 - "$STATE" <<'P' && pass "uninstall leaves no releases" || bad "uninstall leaves releases"
import json,sys
assert json.load(open(sys.argv[1]+"/releases.json"))=={}
P
unset STATE

# 9. platform input checks (no secrets needed to see them fail)
STATE=""; run p1 -e runai_mode=platform
[ $rc -ne 0 ] && grep -q "runai_platform_domain" <<<"$out" && pass "platform needs a domain" || bad "platform domain check"
run p2 -e runai_mode=platform -e runai_platform_domain=runai.lab.test -e runai_platform_admin_password=weak
[ $rc -ne 0 ] && pass "platform refuses a weak admin login" || bad "weak login"
grep -q "weak" <<<"$out" && bad "login value leaked into output" || pass "login value not printed"
unset STATE

# 10. exposure: address selection and Gateway API (fake helm/kubectl)
gw() {  # gw <label> <extra ansible args...>; the label names the case where it is called
  shift
  : "${STATE:=$(mktemp -d)}"; export FAKE_STATE="$STATE"
  out="$(ansible-playbook -i localhost, "$HERE/gateway.yml" "$@" 2>&1)"; rc=$?
}
jq_() { python3 -c "import json,sys; d=json.load(open('$STATE/result.json')); print(eval(sys.argv[1]))" "$1"; }
STATE=""; gw lb -e runai_platform_exposure=ingress
[ $rc -eq 0 ] && [ "$(jq_ "d['address']")" = "192.0.2.60" ] && pass "LoadBalancer address is used instead of the node address" || bad "LoadBalancer address ($rc)"
[ "$(jq_ "d['cp']['global'].get('gatewayAPI')")" = "None" ] && pass "ingress exposure leaves Gateway API values out" || bad "ingress values"
unset STATE
STATE=""; FAKE_LB_IP=none gw lb2 -e runai_platform_exposure=ingress
[ $rc -ne 0 ] && grep -q "No external address" <<<"$out" && pass "no LoadBalancer address stops with an explanation" || bad "LB timeout"
unset STATE
STATE=""; gw np -e runai_platform_exposure=ingress -e runai_platform_ingress_service_type=NodePort
[ $rc -eq 0 ] && [ "$(jq_ "d['address']")" = "192.0.2.10" ] && pass "NodePort keeps the node address" || bad "NodePort address"
unset STATE
STATE=""; gw ov -e runai_platform_exposure=ingress -e runai_platform_ingress_ip=198.51.100.7
[ $rc -eq 0 ] && [ "$(jq_ "d['address']")" = "198.51.100.7" ] && pass "explicit address wins" || bad "explicit address"
unset STATE
STATE=""; gw g1 -e runai_platform_exposure=gateway
g1=$rc
[ $g1 -eq 0 ] && [ "$(jq_ "d['address']")" = "192.0.2.50" ] && pass "gateway exposure uses the Gateway address" || bad "gateway address ($g1)"
API_PIN="$(sed -n 's/^runai_gateway_api_version: "\(.*\)"$/\1/p' "$ROOT/roles/runai/defaults/main.yml")"
grep -q "standard-install.yaml" "$STATE/kubectl.log" && grep -q "$API_PIN/standard-install.yaml" "$STATE/kubectl.log" && pass "Gateway API CRDs pinned to $API_PIN" || bad "CRD pin"
GW_PIN="$(sed -n 's/^runai_gateway_controller_version: "\(.*\)"$/\1/p' "$ROOT/roles/runai/defaults/main.yml")"
python3 - "$STATE" "$GW_PIN" <<'P' && pass "KGateway chart and CRDs pinned to $GW_PIN" || bad "kgateway pin"
import json,sys
r=json.load(open(sys.argv[1]+"/releases.json")); v=sys.argv[2]
assert r["kgateway-system/kgateway"]["chart"]=="kgateway-"+v and r["kgateway-system/kgateway-crds"]["chart"]=="kgateway-crds-"+v, r
P
python3 - "$STATE" <<'P' && pass "gateway values: ingress off, Gateway on, path routing" || bad "gateway values"
import json,sys
d=json.load(open(sys.argv[1]+"/result.json"))
g=d["cp"]["global"]; assert g["ingress"]["enabled"] is False and g["gatewayAPI"]["enabled"] is True, g
assert g["gatewayAPI"]["parentRefs"]==[{"name":"runai-gateway","namespace":"runai"}], g
c=d["cluster"]["clusterConfig"]["global"]; assert c["ingress"]["enabled"] is False and c["gatewayAPI"]["name"]=="runai-gateway" and c["subdomainSupport"] is False, c
assert len(d["gateway"]["spec"]["listeners"])==1
P
gw g2 -e runai_platform_exposure=gateway
[ $rc -eq 0 ] && pass "gateway install converges" || bad "gateway rerun"
gw g3 -e runai_platform_exposure=gateway -e runai_test_action=remove
[ $rc -eq 0 ] && [ ! -e "$STATE/gateway" ] && [ ! -e "$STATE/gwcrds" ] && pass "gateway uninstall removes the Gateway and the CRDs it installed" || bad "gateway uninstall ($rc)"
python3 - "$STATE" <<'P' && pass "gateway uninstall removes the controller releases" || bad "controller removal"
import json,sys
assert json.load(open(sys.argv[1]+"/releases.json"))=={}
P
unset STATE
# existing Gateway API CRDs are neither replaced nor removed
STATE="$(mktemp -d)"; echo gateways.gateway.networking.k8s.io > "$STATE/gwcrds"
gw g4 -e runai_platform_exposure=gateway -e runai_gateway_install_controller=false
grep -q "^apply --filename http" "$STATE/kubectl.log" && bad "pre-existing CRDs were re-applied" || pass "pre-existing Gateway API CRDs are left alone"
gw g5 -e runai_platform_exposure=gateway -e runai_gateway_install_controller=false -e runai_test_action=remove
[ -e "$STATE/gwcrds" ] && pass "pre-existing Gateway API CRDs survive uninstall" || bad "foreign CRDs removed"
unset STATE
STATE=""; gw g6 -e runai_platform_exposure=gateway -e runai_gateway_workload_routing=host
python3 - "$STATE" <<'P' && pass "host routing adds the wildcard listener and sub-domain support" || bad "host routing"
import json,sys
d=json.load(open(sys.argv[1]+"/result.json"))
assert len(d["gateway"]["spec"]["listeners"])==2 and d["cluster"]["clusterConfig"]["global"]["subdomainSupport"] is True
P
unset STATE
STATE=""; run bx -e runai_mode=platform -e runai_platform_domain=runai.lab.test -e 'runai_platform_admin_password=Passw0rd!x' -e runai_platform_exposure=bogus
[ $rc -ne 0 ] && pass "unknown exposure refused" || bad "unknown exposure"
unset STATE

# The Python suites beside this script (test_*.py: Gateway lifecycle, the full platform
# path, the filters) are unit tests: scripts/check.sh runs each on its own, alongside this.

exit $fail
