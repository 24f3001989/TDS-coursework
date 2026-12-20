import hmac
import hashlib

key = input("Enter your CTF key: ").encode()

challenges = [
    "Exposed Metrics",
    "View Basket",
    "Forged Feedback"
]

for name in challenges:
    flag = hmac.new(
        key, name.encode(), hashlib.sha1
    ).hexdigest()

    print(f"{name}: {flag}")