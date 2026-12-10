FROM python:3.12-slim
RUN pip install --no-cache-dir pandas==2.2.3
RUN useradd --create-home runner
COPY runner.py /home/runner/runner.py
USER runner
WORKDIR /home/runner
CMD ["python", "runner.py"]
