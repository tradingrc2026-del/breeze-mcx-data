"""Cloud login: swaps the one-time request_token (from the pasted address) for today's access token. Prints no secrets."""
import configparser, json, os, re, sys
from kiteconnect import KiteConnect
import recorder as R

with open(os.environ["GITHUB_EVENT_PATH"]) as f:
    text = json.load(f)["inputs"]["login_address"].strip()
m = re.search(r"request_token=([A-Za-z0-9]+)", text)
tok = m[1] if m else text
if not re.fullmatch(r"[A-Za-z0-9]{10,64}", tok):
    sys.exit("No request_token found. Paste the full address shown after the Zerodha login.")
print("::add-mask::" + tok)
key, secret = os.environ.get("KITE_API_KEY", "").strip(), os.environ.get("KITE_API_SECRET", "").strip()
if not key or not secret:
    sys.exit("Add the KITE_API_KEY and KITE_API_SECRET repository secrets first.")
try:
    acc = KiteConnect(api_key=key).generate_session(tok, api_secret=secret)["access_token"]
except Exception as e:
    sys.exit(f"Zerodha refused the login ({type(e).__name__}). The address works once and only for a few minutes: sign in again and rerun.")
print("::add-mask::" + acc)
with open(os.path.join(R.HERE, "token.json"), "w") as f:
    json.dump({"day": str(R.now().date()), "access_token": acc}, f)
c = configparser.ConfigParser()
c.read(os.path.join(R.HERE, "config.template.ini"))
c["kite"]["api_key"], c["kite"]["api_secret"] = key, secret
with open(os.path.join(R.HERE, "config.ini"), "w") as f:
    c.write(f)
print("Logged in to Zerodha.")
