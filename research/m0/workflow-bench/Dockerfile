FROM python@sha256:519591d6871b7bc437060736b9f7456b8731f1499a57e22e6c285135ae657bf7
COPY requirements.lock /tmp/rr-requirements.lock
RUN python -m pip install --no-cache-dir -r /tmp/rr-requirements.lock && python -m pip check
