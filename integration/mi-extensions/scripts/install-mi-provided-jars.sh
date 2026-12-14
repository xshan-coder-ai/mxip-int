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

# Written straight into the local repository layout: no Maven plugin, no network (Maven Central answered
# HTTP 429 to CI runners for minutes at a time). Maven treats these as locally installed artifacts.
M2_REPO="${M2_REPO:-${MAVEN_REPO_LOCAL:-$HOME/.m2/repository}}"
put_artifact() {  # jar groupId artifactId version
  local dir="$M2_REPO/${2//.//}/$3/$4"
  mkdir -p "$dir"
  cp "$1" "$dir/$3-$4.jar"
  cat > "$dir/$3-$4.pom" <<POM
<?xml version="1.0" encoding="UTF-8"?>
<project xmlns="http://maven.apache.org/POM/4.0.0">
  <modelVersion>4.0.0</modelVersion>
  <groupId>$2</groupId>
  <artifactId>$3</artifactId>
  <version>$4</version>
  <packaging>jar</packaging>
  <description>Provided by $IMAGE (not published publicly)</description>
</project>
POM
}

find_jar() {  # $1 = artifact base name; matches name_ver.jar (OSGi) or name-ver.jar
  find "$WORK" -type f \( -name "$1_*.jar" -o -name "$1-[0-9]*.jar" \) | sort | head -1
}

install() {  # groupId artifactId version basename
  local jar; jar="$(find_jar "$4")"
  if [[ -z "$jar" ]]; then echo "ERROR: $4 jar not found in $IMAGE" >&2; exit 1; fi
  echo "installing $(basename "$jar") as $1:$2:$3"
  put_artifact "$jar" "$1" "$2" "$3"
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
put_artifact "$AXIOM_JAR" org.apache.ws.commons.axiom.wso2 axiom 1.2.11.wso2v4
