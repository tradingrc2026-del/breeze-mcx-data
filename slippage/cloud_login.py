"""Cloud login. Morning: swaps the one-time request_token (from the pasted address) for today's access token.
Afternoon (`resume`): unlocks the access token the morning job passed on. Prints no secrets."""
import configparser, json, os, re, subprocess, sys
from kiteconnect import KiteConnect
import recorder as R

key, secret = os.environ.get("KITE_API_KEY", "").strip(), os.environ.get("KITE_API_SECRET", "").strip()
if not key or not secret:
    sys.exit("Add the KITE_API_KEY and KITE_API_SECRET repository secrets first.")

if "check" in sys.argv:
    bad = [n for n, v, size in (("KITE_API_KEY", key, 16), ("KITE_API_SECRET", secret, 32)) if not (v.isalnum() and len(v) == size)]
    print("Both Zerodha secrets are present." + (f" WARNING: {' and '.join(bad)} has an unusual length or a stray character; check it was copied fully." if bad else " Their format looks right."))
    sys.exit(0)


def lock(text, *mode):
    """AES-256 with the API secret as the key, so the token never leaves the job readable."""
    return subprocess.run(["openssl", "enc", "-aes-256-cbc", "-pbkdf2", "-iter", "200000", "-a", "-A", *mode, "-pass", "env:PASS_"],
                          input=text, text=True, capture_output=True, check=True, env={**os.environ, "PASS_": secret}).stdout.strip()


if "resume" in sys.argv:
    acc = lock(os.environ["LOCKED_TOKEN"], "-d")
else:
    with open(os.environ["GITHUB_EVENT_PATH"]) as f:
        text = json.load(f)["inputs"]["login_address"].strip()
    m = re.search(r"request_token=([A-Za-z0-9]+)", text)
    tok = m[1] if m else text
    if not re.fullmatch(r"[A-Za-z0-9]{10,64}", tok):
        sys.exit("No request_token found. Paste the full address shown after the Zerodha login.")
    print("::add-mask::" + tok)
    try:
        acc = KiteConnect(api_key=key).generate_session(tok, api_secret=secret)["access_token"]
    except Exception as e:
        sys.exit(f"Zerodha refused the login ({type(e).__name__}). The address works once and only for a few minutes: sign in again and rerun.")
print("::add-mask::" + acc)
if "resume" not in sys.argv:
    k = KiteConnect(api_key=key, access_token=acc)
    try:
        k.ltp("NSE:NIFTY 50")
        print("Live prices are available on this app.")
    except Exception as e:
        sys.exit(f"Signed in, but Zerodha gave no live prices ({type(e).__name__}). The app must be the paid Connect type.")
with open(os.path.join(R.HERE, "token.json"), "w") as f:
    json.dump({"day": str(R.now().date()), "access_token": acc}, f)
c = configparser.ConfigParser()
c.read(os.path.join(R.HERE, "config.template.ini"))
c["kite"]["api_key"], c["kite"]["api_secret"] = key, secret
c["record"]["windows"], c["record"]["mcx_windows"] = os.environ["INDEX_WINDOW"], os.environ["MCX_WINDOW"]
with open(os.path.join(R.HERE, "config.ini"), "w") as f:
    c.write(f)
if "resume" not in sys.argv:
    with open(os.environ["GITHUB_OUTPUT"], "a") as f:
        f.write("locked=" + lock(acc) + "\n")
print("Logged in to Zerodha.")
