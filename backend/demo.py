from git import Repo
from threading import Lock

lock = Lock()


def fixture(root):
    folder = root / "demostore"
    with lock:
        if (folder / ".git").exists():
            return
        repo = Repo.init(folder)
        with repo.config_writer() as cfg:
            cfg.set_value("user", "name", "ChangeGuard")
            cfg.set_value("user", "email", "demo@example.org")
        src = {
            "payment.py": 'def pay(total):\n    return {"amount": total}\n',
            "order.py": 'from payment import pay\ndef order(total):\n    return pay(total)["amount"]\n',
            "checkout.py": "from order import order\ndef submit(): return order(100)\n",
            "receipt.py": "from order import order\ndef render(): return str(order(100))\n",
            "test_store.py": 'from checkout import submit\nfrom receipt import render\ndef test_checkout():\n    assert submit()==100 and render()=="100"\n',
            "notification.py": "def notify(message): return message\n",
            "inventory.py": "def stock(): return 100\n",
        }
        for name, s in src.items():
            (folder / name).write_text(s)
        repo.index.add(list(src))
        repo.index.commit("Stable checkout")
        repo.create_tag("baseline")
        (folder / "payment.py").write_text(
            src["payment.py"].replace("amount", "total_amount")
        )
        repo.index.add(["payment.py"])
        repo.index.commit("Rename payment field")
        repo.create_tag("renamed")
        repo.close()


def chain(root):
    folder = root / "servicechain"
    with lock:
        if (folder / ".git").exists():
            return
        with Repo.init(folder) as repo:
            with repo.config_writer() as cfg:
                cfg.set_value("user", "name", "ChangeGuard")
                cfg.set_value("user", "email", "demo@example.org")
            prefix = "from fastapi import FastAPI\nimport httpx\napp = FastAPI()\n"
            src = {
                "payment.py": '@app.get("/payment")\ndef payment():\n    return {"amount": 90}\n',
                "order.py": '@app.get("/order")\ndef order():\n    return {"paid": httpx.get("http://payment/payment").json()["amount"]}\n',
                "notification.py": '@app.get("/notice")\ndef notice():\n    return httpx.get("http://order/order").json()\n',
                "inventory.py": '@app.get("/stock")\ndef stock():\n    return {"count": 3}\n',
            }
            for path, code in src.items():
                (folder / path).write_text(prefix + code)
            repo.index.add(list(src))
            repo.index.commit("Working HTTP contracts")
            (folder / "payment.py").write_text(
                prefix + src["payment.py"].replace("amount", "total_amount")
            )
            repo.index.add(["payment.py"])
            repo.index.commit("Rename amount in payment response")
