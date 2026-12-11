# syntax=docker/dockerfile:1.10
FROM python:3.12.16-slim@sha256:aa943ce411423c7582288f18707ff66eddcbaeb510502d747a72aeb34f30d159

WORKDIR /app

# git fetches atoloans-auth-client from the private atoloan-auth repo
RUN apt-get update && apt-get install -y --no-install-recommends git && rm -rf /var/lib/apt/lists/*

COPY requirements.txt .
# The read-only GitHub token is a build secret, given to git through GIT_CONFIG_*
# for this one command only, so it's in no layer, file or image history.
#   docker build --secret id=github_token,env=AUTH_CLIENT_READ_TOKEN .
RUN --mount=type=secret,id=github_token,env=GITHUB_TOKEN \
    GIT_CONFIG_COUNT=1 \
    GIT_CONFIG_KEY_0="url.https://x-access-token:${GITHUB_TOKEN}@github.com/gandhiforum3-png/atoloan-auth.insteadOf" \
    GIT_CONFIG_VALUE_0="https://github.com/gandhiforum3-png/atoloan-auth" \
    pip install --no-cache-dir -r requirements.txt

COPY . .

# Unprivileged runtime user (UID matches atoloan-backend's k8s runAsUser)
RUN useradd --uid 10001 --no-create-home --shell /usr/sbin/nologin app
USER 10001

EXPOSE 8000

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
