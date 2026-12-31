#!/usr/bin/env bash
# The authorization lab: API Manager 4.7.0, Micro Integrator 4.6.0 and OPA 1.4.2 as local processes, no containers.
#
#   labs/authz/lab.sh up            download (once), configure and start; about 2 minutes after the download
#   labs/authz/lab.sh test [case]   run the cases (all, or: scope-role app-scope api-key bound-token opa mi-jwt)
#   labs/authz/lab.sh logs          the last lines of every server log
#   labs/authz/lab.sh down          stop everything and remove the servers, keys and tokens; the downloads stay
#
# Needs Linux x86-64, Java 21 (JAVA_HOME), Python 3, openssl, curl, unzip, about 4 GB of free memory and 5 GB of disk.
# AUTHZ_LAB_DIR moves the lab's directory (default ~/.cache/authz-lab). Keys and certificates are made new by every
# `up` and never leave that directory. For a workstation or a CI runner only: the servers keep their default passwords.
set -euo pipefail
HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
LAB=${AUTHZ_LAB_DIR:-$HOME/.cache/authz-lab}
GET=$LAB/downloads RUN=$LAB/run WORK=$LAB/run/work
AM=$RUN/wso2am-4.7.0 MI=$RUN/wso2mi-4.6.0
PORTS="8093 8094 8181 8243 8253 8280 8290 9164 9443"
unset JAVA_TOOL_OPTIONS _JAVA_OPTIONS          # the servers call each other on loopback only: no inherited proxy settings

say() { echo "authz-lab: $*"; }
die() { echo "authz-lab: $*" >&2; exit 1; }

fetch() { # file sha256 url
  local f=$GET/$1
  if ! echo "$2  $f" | sha256sum -c --status 2>/dev/null; then
    say "downloading $1"
    curl -fsSL --retry 3 -o "$f.part" "$3"
    echo "$2  $f.part" | sha256sum -c --status || die "$1: checksum mismatch, file refused"
    mv "$f.part" "$f"
  fi
}

port_open() { (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null; }

wait_for() { # what seconds log command...
  local what=$1 end=$((SECONDS + $2)) log=$3; shift 3
  until "$@" 2>/dev/null; do
    if ((SECONDS > end)); then tail -n 40 "$log" >&2; die "$what did not start in time (log above)"; fi
    sleep 2
  done
  say "$what is up"
}

start() { # name command...
  local name=$1; shift
  setsid "$@" >"$RUN/$name.log" 2>&1 </dev/null &
  echo $! >"$RUN/$name.pid"
}

up() {
  [ "$(uname -s)-$(uname -m)" = Linux-x86_64 ] || die "Linux x86-64 only"
  for t in curl unzip openssl python3 sha256sum setsid; do command -v "$t" >/dev/null || die "$t is missing"; done
  : "${JAVA_HOME:=$(dirname "$(dirname "$(readlink -f "$(command -v javac || echo /nonexistent/bin/javac)")")")}"
  export JAVA_HOME
  "$JAVA_HOME/bin/javac" -version 2>&1 | grep -q '^javac 21\.' || die "JAVA_HOME must be a Java 21 JDK (it is '$JAVA_HOME')"
  [ ! -e "$RUN" ] || die "$RUN exists: run '$0 down' first"
  for p in $PORTS; do ! port_open "$p" || die "port $p is in use"; done
  umask 077
  mkdir -p "$GET" "$WORK"

  local gh=https://github.com
  fetch wso2am-4.7.0.zip 74677e29bad3626280dd1b2534afa51b45a2de700f7964be4a85bce85d83a497 $gh/wso2/product-apim/releases/download/v4.7.0/wso2am-4.7.0.zip
  fetch wso2mi-4.6.0.zip 2ed98d06b4908e00e40011ffbb690e5c4efaacf05700235c5d0dc2f69fc67d7a $gh/wso2/product-micro-integrator/releases/download/v4.6.0/wso2mi-4.6.0.zip
  fetch opa-1.4.2 2c0ccdbbe0b8e2a5d12d9c42d92f1f34f494ffb32d1f3c4ddc36101be637d66f $gh/open-policy-agent/opa/releases/download/v1.4.2/opa_linux_amd64_static
  unzip -q "$GET/wso2am-4.7.0.zip" -d "$RUN"
  unzip -q "$GET/wso2mi-4.6.0.zip" -d "$RUN"
  install -m 700 "$GET/opa-1.4.2" "$RUN/opa"

  # partner and other are registered on the mutual TLS API; idp signs the tokens for Micro Integrator
  openssl genrsa -out "$WORK/idp.key" 2048 2>/dev/null
  for c in partner other; do
    openssl req -x509 -newkey rsa:2048 -nodes -days 7 -subj "/CN=authzlab-$c/O=Authorization lab" \
      -keyout "$WORK/$c.key" -out "$WORK/$c.crt" 2>/dev/null
  done

  python3 "$HERE/configure.py" am "$AM/repository/conf/deployment.toml"
  python3 "$HERE/configure.py" mi "$MI/conf/deployment.toml"
  mkdir -p "$RUN/classes" "$MI/repository/deployment/server/carbonapps"
  "$JAVA_HOME/bin/javac" --release 11 -proc:none -Xlint:-options -d "$RUN/classes" \
    -cp "$(printf '%s:' "$MI"/wso2/components/plugins/{synapse-core,axis2,axiom}*.jar)" "$HERE/mi/errorcode/LabErrorCode.java"
  (cd "$RUN/classes" && python3 -m zipfile -c "$MI/lib/authzlab-errorcode.jar" authzlab/)
  python3 "$HERE/car.py" "$MI/repository/deployment/server/carbonapps/authzlab_1.0.0.car"

  start services python3 "$HERE/services.py" "$WORK"
  start opa "$RUN/opa" run --server --disable-telemetry --addr 127.0.0.1:8181 "$HERE/opa"
  start am env JAVA_OPTS="-Xms512m -Xmx2g" sh "$AM/bin/api-manager.sh"
  start mi sh "$MI/bin/micro-integrator.sh"
  wait_for "stand-ins" 30 "$RUN/services.log" port_open 8094
  wait_for "OPA" 30 "$RUN/opa.log" port_open 8181
  wait_for "Micro Integrator" 120 "$RUN/mi.log" grep -q "Successfully Deployed Carbon Application : authzlab" "$RUN/mi.log"
  wait_for "API Manager" 420 "$RUN/am.log" grep -q "Mgt Console URL" "$RUN/am.log"
}

down() {
  local f pid
  for f in "$RUN"/*.pid; do
    [ -e "$f" ] || continue
    pid=$(cat "$f")
    kill -- "-$pid" 2>/dev/null || true         # its own process group (setsid): the server and its java child
    for _ in $(seq 30); do kill -0 -- "-$pid" 2>/dev/null || break; sleep 1; done
    kill -9 -- "-$pid" 2>/dev/null || true
  done
  rm -rf "${RUN:?}"
  say "stopped; downloads kept in $GET"
}

case ${1:-} in
  up) up ;;
  test) shift; [ -d "$WORK" ] || die "not running: '$0 up' first"; exec python3 "$HERE/cases.py" "$WORK" "$@" ;;
  logs) tail -n 200 "$RUN"/*.log ;;
  down) down ;;
  *) sed -n '2,13s/^# \{0,1\}//p' "$0"; exit 2 ;;
esac
