FROM postgres:16-alpine
RUN apk add --no-cache python3
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /srv/walkie/apps/walkie_admin
COPY apps/walkie_admin/*.py apps/walkie_admin/*.html apps/walkie_admin/*.css apps/walkie_admin/*.js apps/walkie_admin/*.csv ./
USER 1000:1000
ENTRYPOINT ["python3", "server.py", "--container", "--data-dir", "/observations"]
