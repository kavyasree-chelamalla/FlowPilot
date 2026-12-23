FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1 PLAYWRIGHT_BROWSERS_PATH=/opt/playwright
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt && playwright install --with-deps chromium
COPY flowpilot ./flowpilot
COPY static ./static
RUN useradd --create-home --uid 10001 flowpilot && mkdir /data && chown -R flowpilot:flowpilot /data /app /opt/playwright
USER flowpilot
ENV FLOWPILOT_DATA=/data
EXPOSE 8000
CMD ["uvicorn","flowpilot.api:app","--host","0.0.0.0","--port","8000","--proxy-headers"]
