"""Package the two local charts and Dictionary's demo persona manifest."""

import argparse
from pathlib import Path
from shutil import copy2, copytree
import subprocess
from tempfile import TemporaryDirectory


def main():
    root = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--portal-path", type=Path, default=root.parent / "dataportal")
    parser.add_argument("--destination", type=Path, default=Path.cwd())
    parser.add_argument("--helm", default="helm")
    args = parser.parse_args()
    portal_chart = args.portal_path / "charts/data-portal"
    if not (portal_chart / "Chart.yaml").is_file():
        parser.error(f"Portal chart not found at {portal_chart}")

    args.destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="joint-chart-") as temp:
        chart = Path(temp) / "joint-deployment"
        copytree(root / "charts/joint-deployment", chart)
        copytree(root / "charts/data-dictionary", chart / "charts/data-dictionary")
        copytree(portal_chart, chart / "charts/data-portal")
        (chart / "files").mkdir()
        copy2(root / "src/demo/personas.json", chart / "files/personas.json")
        subprocess.run([args.helm, "package", str(chart), "--destination", str(args.destination)], check=True)


if __name__ == "__main__":
    main()
