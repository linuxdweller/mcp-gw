import json
import os
import sys
from concurrent.futures import ThreadPoolExecutor

import test_gateway as g

with ThreadPoolExecutor(len(g.AGENTS)) as pool:
    tokens = dict(zip(g.AGENTS, pool.map(g.token, g.AGENTS)))
path = sys.argv[1]
with open(path + ".tmp", "w") as f:
    json.dump(tokens, f)
os.replace(path + ".tmp", path)
