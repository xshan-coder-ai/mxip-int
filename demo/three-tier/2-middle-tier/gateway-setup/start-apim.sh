#!/bin/sh
# Starts WSO2 API Manager with one addition to its own configuration: the settings in apim-extra.toml.
set -eu
TOML="${WSO2_SERVER_HOME:-/home/wso2carbon/wso2am-4.7.0}/repository/conf/deployment.toml"
grep -q '^\[apim\.jwt\]' "$TOML" || cat /demo/apim-extra.toml >> "$TOML"
exec /home/wso2carbon/docker-entrypoint.sh
