FROM python:3.11-slim

# Install pg_dump, psql, mysqldump CLI tools
RUN apt-get update && apt-get install -y \
    postgresql-client \
    default-mysql-client \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /app

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY . .

# Default: run backup + verify for all configured databases
ENTRYPOINT ["python", "-m", "db_sentinel.backup"]
CMD ["--config", "config.yaml", "--verify"]
