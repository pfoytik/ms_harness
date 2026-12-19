import json, math, os, sys, time
inp, sid, out = sys.argv[1], sys.argv[2], sys.argv[3]
d = json.load(open(inp)); x = d["x"]
# Test hooks: ISHIGAMI_SLEEP=seconds per run; ISHIGAMI_FAIL_FILE=path listing scenario ids to fail
time.sleep(float(os.environ.get("ISHIGAMI_SLEEP", "0")))
ff = os.environ.get("ISHIGAMI_FAIL_FILE")
if ff and os.path.exists(ff) and sid in open(ff).read().split():
    sys.exit("injected failure for scenario " + sid)
y = math.sin(x["x1"]) + d["a"] * math.sin(x["x2"]) ** 2 + d["b"] * x["x3"] ** 4 * math.sin(x["x1"])
json.dump({"y": y}, open(os.path.join(out, f"result_{sid}.json"), "w"))
