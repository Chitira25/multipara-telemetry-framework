# SIMULATED / NON-CLINICAL PROTOTYPE - synthetic data only.
FROM python:3.12-slim

ENV PYTHONDONTWRITEBYTECODE=1 PYTHONUNBUFFERED=1
WORKDIR /app

COPY pyproject.toml README.md ./
COPY src ./src
RUN pip install --no-cache-dir ".[dashboard,report]"

RUN useradd --create-home appuser
USER appuser

EXPOSE 8501
CMD ["streamlit", "run", "src/multipara/ui_dashboard/app.py", "--server.address=0.0.0.0", "--server.port=8501"]
