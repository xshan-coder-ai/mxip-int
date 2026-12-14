#!/usr/bin/env bash
# Installs the Synapse/Axis2 jars shipped INSIDE the pinned MI image into the local Maven repo,
# under the coordinates mi-extensions/pom.xml uses. These wso2vNN builds are not published to
# public Maven repositories, and compiling against the runtime's own jars guarantees a match.
# Usage: scripts/install-mi-provided-jars.sh [image]   (default wso2/wso2mi:4.6.0)
set -euo pipefail
IMAGE="${1:-wso2/wso2mi:4.6.0}"
SYNAPSE_VERSION=4.1.0-wso2v48
AXIS2_VERSION=1.6.1-wso2v127
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"; docker rm -f mi-jars >/dev/null 2>&1 || true' EXIT

docker pull -q "$IMAGE" >/dev/null
docker create --name mi-jars "$IMAGE" >/dev/null
HOME_DIR="$(docker inspect -f '{{range .Config.Env}}{{println .}}{{end}}' "$IMAGE" | sed -n 's/^WSO2_SERVER_HOME=//p')"
HOME_DIR="${HOME_DIR:-/home/wso2carbon/wso2mi-4.6.0}"
docker cp "mi-jars:${HOME_DIR}/wso2" "$WORK/wso2"
docker cp "mi-jars:${HOME_DIR}/lib" "$WORK/lib" 2>/dev/null || true

# Maven Central rate-limits CI runners (HTTP 429): retry with backoff.
mvn_retry() {
  local n
  for n in 1 2 3 4 5; do
    mvn "$@" && return 0
    echo "mvn failed (attempt $n), retrying in $((n * 20)) s" >&2; sleep $((n * 20))
  done
  return 1
}

find_jar() {  # $1 = artifact base name; matches name_ver.jar (OSGi) or name-ver.jar
  find "$WORK" -type f \( -name "$1_*.jar" -o -name "$1-[0-9]*.jar" \) | sort | head -1
}

install() {  # groupId artifactId version basename
  local jar; jar="$(find_jar "$4")"
  if [[ -z "$jar" ]]; then echo "ERROR: $4 jar not found in $IMAGE" >&2; exit 1; fi
  echo "installing $(basename "$jar") as $1:$2:$3"
  mvn_retry -B -q -ntp org.apache.maven.plugins:maven-install-plugin:3.1.4:install-file -Dfile="$jar" -DgroupId="$1" -DartifactId="$2" -Dversion="$3" \
      -Dpackaging=jar -DgeneratePom=true
}

install org.apache.synapse synapse-core    "$SYNAPSE_VERSION" synapse-core
install org.apache.synapse synapse-commons "$SYNAPSE_VERSION" synapse-commons
install org.apache.axis2.wso2 axis2        "$AXIS2_VERSION"   axis2

# vscode-car-plugin 5.4.21 resolves org.apache.ws.commons.axiom.wso2:axiom:1.2.11.wso2v4 transitively;
# that build is no longer on any public repository. The plugin depends on axiom-impl 1.2.20 directly
# (wso2/maven-tools vscode-car-plugin/pom.xml), so this coordinate only has to resolve. Use MI's own
# axiom bundle; fall back to an empty jar. Remove once WSO2 republishes the artifact.
AXIOM_JAR="$(find_jar axiom)"
if [[ -z "$AXIOM_JAR" ]]; then
  mkdir -p "$WORK/empty" && (cd "$WORK/empty" && jar cf ../axiom-shim.jar -C . .) && AXIOM_JAR="$WORK/axiom-shim.jar"
fi
echo "installing $(basename "$AXIOM_JAR") as org.apache.ws.commons.axiom.wso2:axiom:1.2.11.wso2v4 (CAR plugin shim)"
mvn_retry -B -q -ntp org.apache.maven.plugins:maven-install-plugin:3.1.4:install-file -Dfile="$AXIOM_JAR" -DgroupId=org.apache.ws.commons.axiom.wso2 \
    -DartifactId=axiom -Dversion=1.2.11.wso2v4 -Dpackaging=jar -DgeneratePom=true
