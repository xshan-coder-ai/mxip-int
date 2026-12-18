# syntax=docker/dockerfile:1.7
FROM maven:3.9-eclipse-temurin-21 AS build
WORKDIR /src
# Optional Maven Central mirror (CI passes one: KNOWN_ISSUES M34); empty = Maven Central directly.
ARG MAVEN_MIRROR=""
RUN if [ -n "$MAVEN_MIRROR" ]; then \
      printf '<settings><mirrors><mirror><id>build-mirror</id><mirrorOf>central</mirrorOf><url>%s</url></mirror></mirrors></settings>\n' \
        "$MAVEN_MIRROR" > /usr/share/maven/conf/settings.xml; fi
COPY pom.xml .
# Maven Central rate-limits shared CI egress (429): retry with backoff; -U re-requests after a cached failure (M30).
RUN --mount=type=cache,target=/root/.m2 ok=0; for i in 1 2 3 4; do mvn -q -B -U dependency:go-offline && ok=1 && break; \
      echo "maven retry $i"; sleep $((i * 30)); done; [ "$ok" = 1 ]
COPY src src
RUN --mount=type=cache,target=/root/.m2 mvn -q -B -DskipTests package \
 && java -Djarmode=tools -jar target/mxtl-ledger-*.jar extract --layers --launcher --destination /out

FROM eclipse-temurin:21-jre-noble
# Apply OS security fixes newer than the base image (Trivy gate: fixed HIGH/CRITICAL fail the build).
# Retry: Ubuntu mirrors briefly serve mismatched indexes during sync (KNOWN_ISSUES M30).
RUN ok=0; for i in 1 2 3 4; do apt-get update && ok=1 && break; echo "apt index retry $i"; rm -rf /var/lib/apt/lists/*; sleep 20; done; [ "$ok" = 1 ] \
 && apt-get -y upgrade --no-install-recommends && rm -rf /var/lib/apt/lists/*
RUN groupadd -r -g 10001 mxtl && useradd -r -u 10001 -g mxtl mxtl
WORKDIR /app
COPY --from=build /out/dependencies/ ./
COPY --from=build /out/spring-boot-loader/ ./
COPY --from=build /out/snapshot-dependencies/ ./
COPY --from=build /out/application/ ./
USER 10001
EXPOSE 8080
ENV JAVA_TOOL_OPTIONS="-XX:MaxRAMPercentage=75 -XX:+ExitOnOutOfMemoryError"
ENTRYPOINT ["java", "org.springframework.boot.loader.launch.JarLauncher"]
