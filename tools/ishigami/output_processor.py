import json, os


def process(output_dir: str, scenario_id: str) -> dict:
    with open(os.path.join(output_dir, f"result_{scenario_id}.json")) as f:
        return {"y": float(json.load(f)["y"])}
