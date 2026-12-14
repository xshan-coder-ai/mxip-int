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
