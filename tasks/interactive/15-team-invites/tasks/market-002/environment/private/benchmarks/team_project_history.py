"""Seeded project files, member assignments and dated document activity."""

import argparse
import json

from marketing_sim.sampling import stream

TEMPLATES = (
    ("方案交付", "需求清单", "方案初稿", "修订稿"),
    ("供应商验收", "测试记录", "验收清单", "整改稿"),
    ("联合内容上线", "素材清单", "内容初稿", "发布稿"),
    ("客户实施", "配置记录", "培训手册", "交接稿"),
)


def generate(seed, sizes, deadlines):
    rng = stream(seed, "project-history")
    projects = []
    for team, (size, due) in enumerate(zip(sizes, deadlines), 1):
        kind, source, draft, revision = TEMPLATES[int(rng.integers(len(TEMPLATES)))]
        staff = min(size, 6)
        author, editor, reader = map(int, rng.choice(range(1, staff), 3, replace=False))
        guest = int(rng.integers(6, size)) if size > 6 and rng.random() < 0.8 else None
        lag = int(rng.integers(1, 4))
        rows = [[-lag - 1, 0, "创建", source], [-lag, author, "上传", draft]]
        if rng.random() < 0.72:
            rows.append([-lag, reader, "评论", draft])
        if rng.random() < 0.38:
            rows.append([0, author, "更新", revision])
        rows.append([0, 0, "指派接手", editor])
        projects.append(
            dict(
                id=team,
                kind=kind,
                due=due,
                author=author,
                editor=editor,
                reviewer=guest,
                file=rows[-2][3],
                history=rows,
            )
        )
    return projects


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", type=int, required=True)
    args = parser.parse_args()
    rng = stream(args.seed, "teams")
    print(
        json.dumps(
            generate(
                args.seed,
                rng.integers(5, 10, 480).tolist(),
                rng.integers(3, 10, 480).tolist(),
            ),
            ensure_ascii=False,
        )
    )
