import sys
from http.client import HTTPConnection

from submon.config import load_config

# Not urllib: it would ask a proxy that Docker sets for all containers.
connection = HTTPConnection("127.0.0.1", load_config().port, timeout=5)
connection.request("GET", "/readyz")
answer = connection.getresponse()
print(answer.read().decode())
sys.exit(answer.status != 200)
