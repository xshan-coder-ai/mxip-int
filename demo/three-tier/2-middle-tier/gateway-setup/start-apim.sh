#!/bin/sh
# Starts WSO2 API Manager with one addition to its own configuration: the settings in apim-extra.toml.
set -eu
TOML="${WSO2_SERVER_HOME:-/home/wso2carbon/wso2am-4.7.0}/repository/conf/deployment.toml"
grep -q '^\[apim\.jwt\]' "$TOML" || cat /demo/apim-extra.toml >> "$TOML"
# An expired token is refused at once. The default forgives 5 minutes, for computers whose clocks differ.
if ! grep -q '^timestamp_skew' "$TOML"; then
  if grep -q '^\[oauth\]' "$TOML"; then sed -i 's/^\[oauth\]/[oauth]\ntimestamp_skew = "0"/' "$TOML"
  else printf '\n[oauth]\ntimestamp_skew = "0"\n' >> "$TOML"; fi
fi
exec /home/wso2carbon/docker-entrypoint.sh
