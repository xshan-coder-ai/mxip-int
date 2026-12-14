# Derived MI image (CH-77): GA base for dev/test; production uses the subscription image with
# WSO2 Updates from the private registry (set BASE_IMAGE in CI). WSO2_SERVER_HOME is set by the
# base image, as in the MI for VS Code generated Dockerfile.
ARG BASE_IMAGE=wso2/wso2mi:4.6.0
FROM ${BASE_IMAGE}

# PostgreSQL driver (resolved by CI from Maven with a pinned version and checksum, into build/lib)
# and the extension jar with the backend-JWT handler. No downloads at image build time.
COPY --chown=wso2carbon:wso2 build/lib/*.jar ${WSO2_SERVER_HOME}/lib/
COPY --chown=wso2carbon:wso2 mi-extensions/target/mi-extensions-*.jar ${WSO2_SERVER_HOME}/lib/
COPY --chown=wso2carbon:wso2 mi/deployment/deployment.toml ${WSO2_SERVER_HOME}/conf/deployment.toml
COPY --chown=wso2carbon:wso2 mi/target/*.car ${WSO2_SERVER_HOME}/repository/deployment/server/carbonapps/

# RFC 9457 bodies from MXTL (application/problem+json) must build as JSON in BLOCKING calls too. deployment.toml's
# [[custom_message_builders]] reach axis2.xml only; the blocking sender reads axis2_blocking_client.xml, where the
# content type fell back to the XML builder ("Unexpected character '{' in prolog", lab finding F19). Patch the
# template (and any rendered copy); fail the build if the file layout changes.
RUN set -e; n=0; \
    for f in $(find "${WSO2_SERVER_HOME}" -name 'axis2_blocking_client.xml*' -type f); do \
      grep -q 'application/problem+json' "$f" && continue; \
      sed -i 's#<messageBuilders>#<messageBuilders>\n        <messageBuilder contentType="application/problem+json" class="org.apache.synapse.commons.json.JsonStreamBuilder"/>#' "$f"; \
      sed -i 's#<messageFormatters>#<messageFormatters>\n        <messageFormatter contentType="application/problem+json" class="org.apache.synapse.commons.json.JsonStreamFormatter"/>#' "$f"; \
      grep -q 'contentType="application/problem+json"' "$f" && n=$((n+1)) && echo "patched $f"; \
    done; \
    test "$n" -ge 1
