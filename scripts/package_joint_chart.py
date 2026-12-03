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
    parser.add_argument("--platform-common-path", type=Path, default=root.parent / "data-platform-common")
    parser.add_argument("--destination", type=Path, default=Path.cwd())
    parser.add_argument("--helm", default="helm")
    args = parser.parse_args()
    portal_chart = args.portal_path / "charts/data-portal"
    if not (portal_chart / "Chart.yaml").is_file():
        parser.error(f"Portal chart not found at {portal_chart}")

    shared_chart = args.platform_common_path / "charts/platform-app"
    if not (shared_chart / "Chart.yaml").is_file():
        parser.error(f"Shared platform chart not found at {shared_chart}")

    args.destination.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix="joint-chart-") as temp:
        staging = Path(temp)
        chart = staging / "joint-deployment"
        copytree(shared_chart, staging / "data-platform-common/charts/platform-app")
        copytree(root / "charts/joint-deployment", chart)
        for app_chart in (root / "charts/data-dictionary", portal_chart):
            dependency = staging / app_chart.name / "charts" / app_chart.name
            copytree(app_chart, dependency)
            subprocess.run([args.helm, "dependency", "build", str(dependency)], check=True)
            copytree(dependency, chart / "charts" / app_chart.name)
        (chart / "files").mkdir()
        copy2(root / "src/demo/personas.json", chart / "files/personas.json")
        subprocess.run([args.helm, "package", str(chart), "--destination", str(args.destination)], check=True)


if __name__ == "__main__":
    main()
