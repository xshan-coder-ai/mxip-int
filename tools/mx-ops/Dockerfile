# mx-ops tooling image (P-015, M26): the mxops CLI, standard library only. Runs as a non-root user with a read-only
# root filesystem; tokens arrive as environment variables or Secret files, never as arguments.
FROM python:3.13-alpine
# The CLI needs no package manager: drop pip, setuptools and ensurepip's bundled wheels (their vendored libraries are
# what image scanners flag) and keep the interpreter and standard library only.
RUN rm -rf /usr/local/lib/python3*/site-packages/pip* /usr/local/lib/python3*/site-packages/setuptools* \
           /usr/local/lib/python3*/site-packages/wheel* /usr/local/lib/python3*/ensurepip /usr/local/bin/pip* \
 && adduser -D -H -u 10001 mxops
COPY mxops.py /usr/local/bin/mxops
RUN chmod 0555 /usr/local/bin/mxops
USER 10001
ENTRYPOINT ["/usr/local/bin/mxops"]
