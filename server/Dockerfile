FROM python:3.11-slim
ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app
COPY requirements.txt requirements-dev.txt /app/
ARG OFFLINE=false
ARG INSTALL_DEV=false
COPY wheels /wheels
RUN if [ "$OFFLINE" = "true" ]; then \
      pip install --no-cache-dir --no-index --find-links=/wheels -r requirements.txt; \
    else \
      pip install --no-cache-dir -r requirements.txt; \
    fi
RUN if [ "$INSTALL_DEV" = "true" ]; then \
      if [ "$OFFLINE" = "true" ]; then \
        pip install --no-cache-dir --no-index --find-links=/wheels -r requirements-dev.txt; \
      else \
        pip install --no-cache-dir -r requirements-dev.txt; \
      fi; \
    fi
COPY . /app
EXPOSE 8000
# Use the shared entrypoint so proxy-headers / forwarded-allow-ips apply even
# when the image is run directly (not only via docker-compose). See scripts/docker-start.sh.
CMD ["bash", "scripts/docker-start.sh"]
