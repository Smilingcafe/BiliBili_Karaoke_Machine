"""将 vendor/wheels 下全部依赖轮子解压到 vendor/（包目录平铺，供 sys.path 直接导入）"""
import glob
import os
import zipfile

BASE = os.path.dirname(os.path.abspath(__file__))
WHEELS = os.path.join(BASE, "vendor", "wheels")
VENDOR = os.path.join(BASE, "vendor")

count = 0
for whl in sorted(glob.glob(os.path.join(WHEELS, "*.whl"))):
    with zipfile.ZipFile(whl) as z:
        z.extractall(VENDOR)
    count += 1
print(f"已解压 {count} 个依赖包到 {VENDOR}")
