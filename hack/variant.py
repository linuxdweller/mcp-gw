import json
import sys

ns, base, name, port, target = sys.argv[1:6]
args = [a.split("=", 1) for a in sys.argv[6:]]
overrides = [a for a in args if not a[0].startswith("cm:")]
configmaps = {a[0][3:]: a[1] for a in args if a[0].startswith("cm:")}
d = json.load(sys.stdin)
inst = "%s-%s" % (base, name)
labels = {"app.kubernetes.io/name": inst, "app.kubernetes.io/instance": inst}
d["metadata"] = {"name": inst, "namespace": ns, "labels": labels}
d.pop("status", None)
d["spec"]["selector"] = {"matchLabels": dict(labels)}
t = d["spec"]["template"]
t["metadata"] = {"labels": dict(labels)}
for v in t["spec"].get("volumes", []):
    ref = v.get("configMap")
    if ref and ref["name"] in configmaps:
        ref["name"] = configmaps[ref["name"]]
for c in t["spec"]["containers"]:
    env = c.setdefault("env", [])
    for key, value in overrides:
        container, var = key.split("/", 1)
        if container != c["name"]:
            continue
        for e in env:
            if e["name"] == var:
                e.pop("valueFrom", None)
                e["value"] = value
                break
        else:
            env.append({"name": var, "value": value})
svc = {
    "apiVersion": "v1",
    "kind": "Service",
    "metadata": {"name": inst, "namespace": ns},
    "spec": {"selector": dict(labels), "ports": [{"port": int(port), "targetPort": target}]},
}
json.dump({"apiVersion": "v1", "kind": "List", "items": [d, svc]}, sys.stdout)
