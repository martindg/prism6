# prism6

`ipv6-socks-prism.py` is an IPv6 SOCKS5 proxy that randomly selects a
usable global IPv6 source address for each outgoing connection.

## Build and run

```shell
make build
make run
```

## How to Use
1. Run the container
```shell
podman run --rm -it --net=host -p 1080:1080 ghcr.io/martindg/prism6
```
(or if you prefer Docker)
```shell
docker run --rm -it --net=host -p 1080:1080 ghcr.io/martindg/prism6
```

2. Validate the connection
Specify the SOCKS5 proxy scheme; a bare `-x [::1]:1080` makes curl assume an
HTTP proxy.

These 2 invocations should return different IPv6 addresses assuming such are available.

```shell
curl -6 --socks5-hostname '[::1]:1080' https://ifconfig.io
curl -6 --socks5-hostname '[::1]:1080' https://ifconfig.io
```

## IPv6 host generation

On startup, the proxy prints a shell function for generating a random host
address from an IPv6 network prefix. The prefix should contain the first four
groups of a `/64`, without a trailing colon:

```shell
ipv6_host() {
	NET="${1}"
	HOST="$(od -An -N8 -tx2 /dev/urandom | sed -s 's: :\::g')"
	echo "${NET}${HOST}"
}

# Example: generate an address under 2001:db8:1234:5678::/64
ipv6_host '2001:db8:1234:5678:'
```

