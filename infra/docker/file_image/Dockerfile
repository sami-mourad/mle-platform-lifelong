# Only use the allowlisted four-entry tar context prepared by tools/file_image.py.
FROM python:3.13-slim
ARG REVISION
LABEL org.lifelong.file.revision=$REVISION
COPY worker/ /worker/
USER 65532:65532
ENTRYPOINT ["python3","-B","-S","/worker/edge_worker_job.py"]
