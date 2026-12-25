"""把 Trystero（瀏覽器直連，跟朋友打用）從 npm 抓進 src/deckanvil/viewer/static/vendor/trystero/。

uv run python tools/vendor_trystero.py

版本和 SHA-512 寫死在這裡，雜湊不對就停下。檔案內容照原樣，只把 import 的套件名稱改成相對路徑、副檔名改成 .js
（網頁沒有打包步驟；.mjs 在有些 Windows 上會送錯檔案類型，瀏覽器就不執行）。要升級：改 PACKAGES，跑一次，
再跑 tests/e2e/test_e2e_room.py，並用兩台電腦實際連一次。
"""

import base64
import hashlib
import io
import re
import shutil
import tarfile
import urllib.request
from pathlib import Path

OUT = Path(__file__).resolve().parents[1] / "src/deckanvil/viewer/static/vendor/trystero"
PACKAGES = {  # 資料夾 → (套件, 版本, SHA-512, 要的檔案在哪裡)
    "nostr": ("@trystero-p2p/nostr", "0.27.0", "ZkuF64wCwtibGVnKzhrJXsq7DbrT/yNbaeUT9/hUcVZ1SiDAbjSQ5KzJh1lNgnUTKvSG00dqO4hNPbf4KuLuAw==", "package/dist/"),
    "core": ("@trystero-p2p/core", "0.27.0", "8e85VEYLMOUSwBZDr9D+StbMrRYQRWn1egWvgdqHG1OwO//eZEwG9CvslY60D+Yqnq8XhkDobuIdXdBjNu/gnA==", "package/dist/"),
    "secp256k1": ("@noble/secp256k1", "3.3.0", "CK4x4wbZ69I1EoRMb4gtKlRXUwcRliCyuXfdwv93zcj8a9Ghn0JO+Ro8DB8GF+b4wh8wQE7rD6/BMqSxg15VWQ==", "package/index.js"),
}
IMPORTS = {'"@trystero-p2p/core"': '"../core/index.js"', '"@noble/secp256k1"': '"../secp256k1/index.js"'}


def main() -> None:
    shutil.rmtree(OUT, ignore_errors=True)
    for folder, (name, version, sha, wanted) in PACKAGES.items():
        url = f"https://registry.npmjs.org/{name}/-/{name.split('/')[-1]}-{version}.tgz"
        data = urllib.request.urlopen(url, timeout=60).read()
        got = base64.b64encode(hashlib.sha512(data).digest()).decode()
        if got != sha:
            raise SystemExit(f"{name} {version} 的雜湊不對：{got}")
        with tarfile.open(fileobj=io.BytesIO(data)) as tar:
            for m in tar.getmembers():
                license_file = m.name == "package/LICENSE"
                if not m.isfile() or not (license_file or (m.name.startswith(wanted) and m.name.endswith((".mjs", ".js")))):
                    continue
                text = tar.extractfile(m).read().decode("utf-8")
                for old, new in IMPORTS.items():
                    text = text.replace(f"from {old}", f"from {new}")
                text = re.sub(r'(from "\.{1,2}/[^"]+)\.mjs"', r'\1.js"', text)
                rel = "LICENSE" if license_file else m.name.removeprefix("package/dist/").removeprefix("package/")
                out = OUT / folder / re.sub(r"\.mjs$", ".js", rel)
                out.parent.mkdir(parents=True, exist_ok=True)
                out.write_text(text if text.endswith("\n") else text + "\n", encoding="utf-8", newline="\n")
    print(f"寫好 {sum(f.is_file() for f in OUT.rglob('*'))} 個檔案：{OUT}")


if __name__ == "__main__":
    main()
