#!/bin/sh
# Exports the gateway's PUBLIC certificate. MI uses it to check the gateway's signature on every call; the client app
# uses it to know it is talking to the real gateway. The private key never leaves the API Manager image.
set -eu
HOME_DIR="${WSO2_SERVER_HOME:-/home/wso2carbon/wso2am-4.7.0}"
KEYTOOL="$(command -v keytool || echo "${JAVA_HOME:-/opt/java/openjdk}/bin/keytool")"
"$KEYTOOL" -exportcert -rfc -alias wso2carbon -storepass wso2carbon \
  -keystore "$HOME_DIR/repository/resources/security/wso2carbon.jks" > /out/gateway-jwt.pem
grep -q 'BEGIN CERTIFICATE' /out/gateway-jwt.pem
cp /out/gateway-jwt.pem /partner/gateway-cert.pem
chmod 644 /out/gateway-jwt.pem /partner/gateway-cert.pem
