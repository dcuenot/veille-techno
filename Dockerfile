ARG BUILD_FROM
FROM ${BUILD_FROM}

RUN apk add --no-cache \
    python3 \
    py3-pip \
    ffmpeg \
    nodejs \
    npm \
    dcron \
    jq

# Claude CLI for the subscription backend (pinned, self-updates off).
ARG CLAUDE_CODE_VERSION=2.1.289
RUN npm install -g "@anthropic-ai/claude-code@${CLAUDE_CODE_VERSION}" && npm cache clean --force
ENV DISABLE_UPDATES=1 DISABLE_AUTOUPDATER=1

WORKDIR /app

COPY requirements.txt .
RUN pip3 install --no-cache-dir --break-system-packages -r requirements.txt

COPY src/ src/
COPY config/settings.example.yaml config/settings.example.yaml
COPY run.sh /

RUN chmod a+x /run.sh

ENTRYPOINT []
CMD [ "/run.sh" ]
