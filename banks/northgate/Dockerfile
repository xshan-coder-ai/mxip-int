# Northgate Bank. Build from the repository root, so that the bank's books go in unchanged:
#   docker build -f banks/northgate/Dockerfile -t northgate-bank .
FROM python:3.13-alpine
RUN adduser -D -H -u 10002 northgate && mkdir /data && chown northgate /data
COPY demo/three-apps/banks/bank.py banks/northgate/server.py /app/
COPY banks/northgate/web /app/web
USER 10002
VOLUME /data
EXPOSE 8080 8443
HEALTHCHECK --interval=10s --timeout=3s --retries=6 CMD ["wget", "-qO-", "http://127.0.0.1:8080/health"]
CMD ["python3", "-I", "/app/server.py"]
