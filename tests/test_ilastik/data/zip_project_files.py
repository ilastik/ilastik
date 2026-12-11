import os
import zipfile

existing = [proj for proj in os.listdir(".") if proj.endswith(".ilp")]
assert len(existing) == 33, f"expected exactly 33 project files, found {len(existing)}"

projects = zipfile.ZipFile("test_projects.zip", mode="w", compression=zipfile.ZIP_DEFLATED)

for name in os.listdir("."):
    if name.endswith(".ilp"):
        projects.write(name)
        print("zipped " + name)
