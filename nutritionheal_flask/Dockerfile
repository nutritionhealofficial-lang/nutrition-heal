FROM python:3.12-slim
WORKDIR /app
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt
COPY . .
ENV FLASK_ENV=production DATABASE_PATH=/data/nutritionheal.db
EXPOSE 8000
CMD ["gunicorn", "app:app", "--workers", "2", "--bind", "0.0.0.0:8000"]
