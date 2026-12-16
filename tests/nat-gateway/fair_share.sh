#!/bin/sh
# fair_share.sh TRAFFIC UNIT FLOWS: in a network namespace of its own, two nodes behind a gateway
# that runs UNIT's commands on ext0; prints what each node moved (traffic.py), alone and
# then one with FLOWS connections beside one with a single.
set -e
mount -t tmpfs t /run; mkdir /run/netns; ip link set lo up
for n in out n1 n2; do ip netns add $n; ip -n $n link set lo up; done
ip link add ext0 type veth peer name e netns out; ip link add a1 type veth peer name e netns n1; ip link add a2 type veth peer name e netns n2
ip addr add 192.0.2.1/24 dev ext0; ip addr add 10.9.1.1/24 dev a1; ip addr add 10.9.2.1/24 dev a2
for l in ext0 a1 a2; do ip link set $l up; done
ip -n out addr add 192.0.2.2/24 dev e; ip -n n1 addr add 10.9.1.2/24 dev e; ip -n n2 addr add 10.9.2.2/24 dev e
for n in out n1 n2; do ip -n $n link set e up; done
ip -n n1 route add default via 10.9.1.1; ip -n n2 route add default via 10.9.2.1
echo 1 > /proc/sys/net/ipv4/ip_forward
nft -f - <<N
table inet t {
 chain p { type nat hook postrouting priority srcnat
  oifname "ext0" masquerade
 }
}
N
run() { grep -E "^Exec(StartPre|Start)=" $1 | sed -E 's/^Exec(StartPre|Start)=//' | while read -r c; do case $c in -*) ${c#-} 2>/dev/null || :;; *) $c;; esac; done; }
run $2
ip netns exec out python3 $1 serve x 0 0 & P=$!; sleep 1
for m in download upload; do
ip netns exec n1 python3 $1 $m 192.0.2.2 $3 2 alone
ip netns exec n1 python3 $1 $m 192.0.2.2 $3 3 many & A=$!
ip netns exec n2 python3 $1 $m 192.0.2.2 1 3 one; wait $A
done; kill $P
