# Webhook signing service: JDK-only, no dependencies. Keys arrive as env vars (ESO from Vault).
FROM eclipse-temurin:21-jdk-noble AS build
COPY src/Signer.java /src/Signer.java
RUN javac -d /out /src/Signer.java

FROM eclipse-temurin:21-jre-noble
# Retry: Ubuntu mirrors briefly serve mismatched indexes during sync (KNOWN_ISSUES M30).
RUN ok=0; for i in 1 2 3 4; do apt-get update && ok=1 && break; echo "apt index retry $i"; rm -rf /var/lib/apt/lists/*; sleep 20; done; [ "$ok" = 1 ] \
 && apt-get -y upgrade --no-install-recommends && rm -rf /var/lib/apt/lists/* \
 && groupadd -r -g 10002 signer && useradd -r -u 10002 -g signer signer
COPY --from=build /out /app
USER 10002
EXPOSE 8091
ENTRYPOINT ["java", "-XX:MaxRAMPercentage=60", "-cp", "/app", "Signer"]
