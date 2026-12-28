# Orbit Pay, the client app. Build from the repository root, so that MXIP's own signature check goes in unchanged:
#   docker build -f clients/orbit-pay/Dockerfile -t orbit-pay .
FROM python:3.13-alpine
RUN adduser -D -H -u 10001 orbit && mkdir /data && chown orbit /data
COPY mocks/orbitpay/orbitpay_mock.py clients/orbit-pay/server.py /app/
COPY clients/orbit-pay/web /app/web
USER 10001
VOLUME /data
EXPOSE 8080
HEALTHCHECK --interval=10s --timeout=3s --retries=6 CMD ["wget", "-qO-", "http://127.0.0.1:8080/health"]
CMD ["python3", "-I", "/app/server.py"]
