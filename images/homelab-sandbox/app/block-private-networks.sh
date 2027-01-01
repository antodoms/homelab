#!/bin/sh
# Run once by the online sandbox's init container (root, NET_ADMIN), in the
# pod's own network namespace. Afterwards the sandbox (no NET_ADMIN) can
# reach only the public internet: not the home network, the cluster (pods,
# services, nodes, the Kubernetes API), link-local/metadata addresses or
# any other private range. The one exception is DNS to the cluster's DNS
# server. Answers to connections made TO the pod (the chat calling it)
# still go out. No IPv6 at all.
set -eu
DNS=$(awk '/^nameserver/ {print $2; exit}' /etc/resolv.conf)

iptables -w -F OUTPUT
iptables -w -A OUTPUT -o lo -j ACCEPT
iptables -w -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
if [ -n "$DNS" ]; then
  iptables -w -A OUTPUT -d "$DNS" -p udp --dport 53 -j ACCEPT
  iptables -w -A OUTPUT -d "$DNS" -p tcp --dport 53 -j ACCEPT
fi
for net in 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 \
           172.16.0.0/12 192.0.0.0/24 192.0.2.0/24 192.88.99.0/24 192.168.0.0/16 \
           198.18.0.0/15 198.51.100.0/24 203.0.113.0/24 224.0.0.0/4 240.0.0.0/4; do
  iptables -w -A OUTPUT -d "$net" -j REJECT
done

if ip6tables -w -F OUTPUT 2>/dev/null; then
  ip6tables -w -A OUTPUT -o lo -j ACCEPT
  ip6tables -w -A OUTPUT -m conntrack --ctstate ESTABLISHED,RELATED -j ACCEPT
  ip6tables -w -A OUTPUT -j REJECT
fi

echo "Outgoing traffic limited to the public internet (DNS via ${DNS:-none}):"
iptables -w -S OUTPUT
