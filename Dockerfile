# The published image. scripts/release.py builds it with build/release-vX.Y.Z as the context.
FROM python:3.12-slim-bookworm
ARG WHEEL
COPY ${WHEEL} /tmp/
RUN pip install --no-cache-dir --disable-pip-version-check /tmp/${WHEEL} \
 && rm /tmp/${WHEEL} \
 && useradd --create-home --uid 1000 pg \
 && install -d -o pg -g pg /data
USER pg
# pg keeps its working files in .pg/ under the current directory.
WORKDIR /data
ENTRYPOINT ["pg"]
