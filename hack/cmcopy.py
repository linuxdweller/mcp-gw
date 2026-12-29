import json
import sys

name = sys.argv[1]
labels = dict(a.split("=", 1) for a in sys.argv[2:])
d = json.load(sys.stdin)
d["metadata"] = {"name": name, "namespace": d["metadata"]["namespace"], "labels": labels}
json.dump(d, sys.stdout)
