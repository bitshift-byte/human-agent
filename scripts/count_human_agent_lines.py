#!/usr/bin/env python3
"""统计 human_agent 目录下所有 Python 文件的总行数（含子目录）。"""
import os
import sys

ROOT = "human_agent"
LOG = "data/logs/task_7991f93d_linecount.log"

def main():
    total_lines = 0
    file_count = 0
    lines = []
    for dirpath, dirnames, filenames in os.walk(ROOT):
        dirnames[:] = [d for d in dirnames if not d.startswith(".")]
        for name in sorted(filenames):
            if name.endswith(".py"):
                path = os.path.join(dirpath, name)
                with open(path, "r", encoding="utf-8", errors="replace") as f:
                    n = sum(1 for _ in f)
                total_lines += n
                file_count += 1
                lines.append(f"{path}\t{n}")

    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "w", encoding="utf-8") as f:
        f.write(f"# task_7991f93d 统计结果\n")
        f.write(f"files={file_count}\n")
        f.write(f"total_lines={total_lines}\n\n")
        f.write("\n".join(lines) + "\n")

    print(f"files={file_count} total_lines={total_lines}")
    return 0 if file_count > 0 else 1

if __name__ == "__main__":
    sys.exit(main())
