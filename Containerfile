FROM alpine:3.21

RUN apk add --no-cache python3

COPY src/ipv6-socks-prism.py /app/ipv6-socks-prism.py

USER nobody

EXPOSE 1080/tcp

STOPSIGNAL SIGINT

CMD ["python3", "/app/ipv6-socks-prism.py"]
