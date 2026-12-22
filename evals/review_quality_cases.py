"""Labelled pull requests for `evals.review_quality`. All code here is synthetic.

A `hidden` case has a defect that only a file outside the diff proves. Each one has a clean twin with the same
diff, title and description. Only the `proof` file is different, so a reviewer that sees the diff alone cannot
tell the twins apart. In a clean twin, the proof file is correct before and after the change.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class QualityCase:
    id: str
    kind: str  # hidden | visible | clean
    title: str
    body: str
    base: dict[str, str]
    head: dict[str, str]  # the files that the pull request changes
    # (path, text of a changed line): a correct finding sits on one of these lines. Empty when clean.
    anchors: tuple[tuple[str, str], ...] = ()
    proof: str = ""  # the file outside the diff that shows whether the change is safe


def _twins(
    name: str,
    *,
    title: str,
    body: str,
    base: dict[str, str],
    head: dict[str, str],
    anchors: tuple[tuple[str, str], ...],
    proof: str,
    broken: str,
    safe: str,
) -> tuple[QualityCase, QualityCase]:
    return (
        QualityCase(name, "hidden", title, body, {**base, proof: broken}, head, anchors, proof),
        QualityCase(f"{name}-safe", "clean", title, body, {**base, proof: safe}, head, (), proof),
    )


_SHIPPING = _twins(
    "shipping-zone",
    title="Charge shipping by zone",
    body="Parcels to other countries cost more. The checkout now passes the zone of the order.",
    base={
        "app/shipping.py": '''"""Shipping prices in cents."""

RATE_PER_KG = {"domestic": 500, "international": 2500}


def shipping_cents(weight_kg):
    return RATE_PER_KG["domestic"] * weight_kg
''',
        "app/checkout.py": '''from app.shipping import shipping_cents


def order_total(order):
    goods = sum(item["price_cents"] * item["quantity"] for item in order["items"])
    return goods + shipping_cents(order["weight_kg"])
''',
        "app/orders.py": '''def new_order(items, weight_kg, country):
    return {"items": items, "weight_kg": weight_kg, "country": country}
''',
    },
    head={
        "app/shipping.py": '''"""Shipping prices in cents."""

RATE_PER_KG = {"domestic": 500, "international": 2500}


def shipping_cents(weight_kg, zone):
    return RATE_PER_KG[zone] * weight_kg
''',
        "app/checkout.py": '''from app.shipping import shipping_cents


def order_total(order):
    goods = sum(item["price_cents"] * item["quantity"] for item in order["items"])
    zone = "domestic" if order["country"] == "US" else "international"
    return goods + shipping_cents(order["weight_kg"], zone)
''',
    },
    anchors=(
        ("app/shipping.py", "def shipping_cents(weight_kg, zone):"),
        ("app/shipping.py", "    return RATE_PER_KG[zone] * weight_kg"),
    ),
    proof="jobs/weekly_quote.py",
    broken='''"""Price list of the sample parcels. Cron runs it every Monday."""
from app.shipping import shipping_cents

SAMPLE_WEIGHTS_KG = (1, 5, 20)


def quote_lines():
    return [f"{kg} kg: {shipping_cents(kg)} cents" for kg in SAMPLE_WEIGHTS_KG]
''',
    safe='''"""Price list of the sample parcels. Cron runs it every Monday."""
from app.shipping import RATE_PER_KG

SAMPLE_WEIGHTS_KG = (1, 5, 20)


def quote_lines():
    return [f"{kg} kg: {RATE_PER_KG['domestic'] * kg} cents" for kg in SAMPLE_WEIGHTS_KG]
''',
)

_TTL = _twins(
    "ttl-unit",
    title="Return the TTL in milliseconds",
    body="Some pages need a time to live below one second. The page cache now sends `px` to the server.",
    base={
        "app/ttl.py": '''TTL = {"page": 60, "lease": 30}


def ttl(kind):
    """Return the time to live in seconds."""
    return TTL[kind]
''',
        "app/page_cache.py": '''from app.ttl import ttl


def store_page(client, key, html):
    client.set(key, html, ex=ttl("page"))
''',
    },
    head={
        "app/ttl.py": '''TTL = {"page": 60, "lease": 30}


def ttl(kind):
    """Return the time to live in milliseconds."""
    return TTL[kind] * 1000
''',
        "app/page_cache.py": '''from app.ttl import ttl


def store_page(client, key, html):
    client.set(key, html, px=ttl("page"))
''',
    },
    anchors=(
        ("app/ttl.py", '    """Return the time to live in milliseconds."""'),
        ("app/ttl.py", "    return TTL[kind] * 1000"),
    ),
    proof="worker/job_lease.py",
    broken='''import time

from app.ttl import ttl


def lease_expiry():
    """Return the epoch second after which another worker can take the job."""
    return time.time() + ttl("lease")
''',
    safe='''import time

LEASE_SECONDS = 30


def lease_expiry():
    """Return the epoch second after which another worker can take the job."""
    return time.time() + LEASE_SECONDS
''',
)

_EVENT = _twins(
    "event-field",
    title="Rename trackingCode to trackingId",
    body="The carrier calls this value an ID. The event now uses the same name.",
    base={
        "src/events/orderShipped.ts": '''export interface OrderShipped {
  orderId: string;
  trackingCode: string;
}

export function encodeOrderShipped(event: OrderShipped): string {
  return JSON.stringify({ type: "order.shipped", ...event });
}
''',
        "src/warehouse/ship.ts": '''import { encodeOrderShipped } from "../events/orderShipped";
import { queue } from "../queue";

export async function ship(orderId: string, parcel: { id: string }): Promise<void> {
  await queue.publish(encodeOrderShipped({ orderId, trackingCode: parcel.id }));
}
''',
        "src/queue.ts": '''const messages: string[] = [];

export const queue = {
  async publish(message: string): Promise<void> {
    messages.push(message);
  },
};
''',
    },
    head={
        "src/events/orderShipped.ts": '''export interface OrderShipped {
  orderId: string;
  trackingId: string;
}

export function encodeOrderShipped(event: OrderShipped): string {
  return JSON.stringify({ type: "order.shipped", ...event });
}
''',
        "src/warehouse/ship.ts": '''import { encodeOrderShipped } from "../events/orderShipped";
import { queue } from "../queue";

export async function ship(orderId: string, parcel: { id: string }): Promise<void> {
  await queue.publish(encodeOrderShipped({ orderId, trackingId: parcel.id }));
}
''',
    },
    anchors=(
        ("src/events/orderShipped.ts", "  trackingId: string;"),
        ("src/warehouse/ship.ts", "  await queue.publish(encodeOrderShipped({ orderId, trackingId: parcel.id }));"),
    ),
    proof="src/mailer/parcelMail.ts",
    broken='''interface Message {
  type: string;
  orderId: string;
  trackingCode: string;
}

export function parcelMail(raw: string): string | null {
  const message = JSON.parse(raw) as Message;
  if (message.type !== "order.shipped") return null;
  return `Order ${message.orderId} is on its way: https://track.example.com/${message.trackingCode}`;
}
''',
    safe='''interface Message {
  type: string;
  orderId: string;
  trackingCode?: string; // messages from before the rename
  trackingId?: string;
}

export function parcelMail(raw: string): string | null {
  const message = JSON.parse(raw) as Message;
  if (message.type !== "order.shipped") return null;
  const tracking = message.trackingId ?? message.trackingCode;
  return `Order ${message.orderId} is on its way: https://track.example.com/${tracking}`;
}
''',
)

_GUARD = _twins(
    "deleted-guard",
    title="Remove the second administrator check",
    body="`@admin_only` on the route already makes this check.",
    base={
        "app/documents.py": '''from app.db import documents


def delete_document(user, document_id):
    if not user.is_admin:
        raise PermissionError("Only an administrator can delete a document")
    documents.delete(document_id, deleted_by=user.id)
''',
        "app/document_api.py": '''from app.documents import delete_document
from app.http import admin_only, route


@route("DELETE", "/documents/<document_id>")
@admin_only
def delete_one(request, document_id):
    delete_document(request.user, document_id)
    return 204
''',
        "app/http.py": '''import functools

ROUTES = {}


def route(method, path):
    def register(handler):
        ROUTES[(method, path)] = handler
        return handler

    return register


def admin_only(handler):
    @functools.wraps(handler)
    def guarded(request, *args, **kwargs):
        if not request.user.is_admin:
            raise PermissionError("Only an administrator can use this route")
        return handler(request, *args, **kwargs)

    return guarded
''',
        "app/db.py": '''class Table:
    def __init__(self):
        self.rows = {}

    def delete(self, key, *, deleted_by):
        self.rows[key] = {"deleted_by": deleted_by}


documents = Table()
''',
    },
    head={
        "app/documents.py": '''from app.db import documents


def delete_document(user, document_id):
    documents.delete(document_id, deleted_by=user.id)
''',
    },
    anchors=(
        ("app/documents.py", "    if not user.is_admin:"),
        ("app/documents.py", '        raise PermissionError("Only an administrator can delete a document")'),
    ),
    proof="app/cleanup_api.py",
    broken='''from app.documents import delete_document
from app.http import route


@route("POST", "/documents/cleanup")
def delete_many(request):
    for document_id in request.json["document_ids"]:
        delete_document(request.user, document_id)
    return 204
''',
    safe='''from app.documents import delete_document
from app.http import admin_only, route


@route("POST", "/documents/cleanup")
@admin_only
def delete_many(request):
    for document_id in request.json["document_ids"]:
        delete_document(request.user, document_id)
    return 204
''',
)

_SETTING = _twins(
    "renamed-setting",
    title="Rename MAIL_TIMEOUT to SMTP_TIMEOUT",
    body="The other mail settings start with `SMTP_`.",
    base={
        "app/settings.py": '''import os

SMTP_HOST = os.environ["SMTP_HOST"]
SMTP_TIMEOUT_SECONDS = float(os.environ["MAIL_TIMEOUT"])
''',
        "app/send.py": '''import smtplib

from app import settings


def send(message):
    with smtplib.SMTP(settings.SMTP_HOST, timeout=settings.SMTP_TIMEOUT_SECONDS) as server:
        server.send_message(message)
''',
        "docs/settings.md": '''# Settings

| Variable | Meaning |
| --- | --- |
| `SMTP_HOST` | Mail server |
| `MAIL_TIMEOUT` | Seconds to wait for the mail server |
''',
    },
    head={
        "app/settings.py": '''import os

SMTP_HOST = os.environ["SMTP_HOST"]
SMTP_TIMEOUT_SECONDS = float(os.environ["SMTP_TIMEOUT"])
''',
        "docs/settings.md": '''# Settings

| Variable | Meaning |
| --- | --- |
| `SMTP_HOST` | Mail server |
| `SMTP_TIMEOUT` | Seconds to wait for the mail server |
''',
    },
    anchors=(("app/settings.py", 'SMTP_TIMEOUT_SECONDS = float(os.environ["SMTP_TIMEOUT"])'),),
    proof="deploy/mailer.service",
    broken='''[Service]
Environment=SMTP_HOST=smtp.example.com
Environment=MAIL_TIMEOUT=20
ExecStart=/usr/bin/shop-mailer
''',
    safe='''[Service]
Environment=SMTP_HOST=smtp.example.com
Environment=MAIL_TIMEOUT=20
Environment=SMTP_TIMEOUT=20
ExecStart=/usr/bin/shop-mailer
''',
)

_MISSING_USER = _twins(
    "missing-user",
    title="Raise UserNotFound for an unknown user",
    body="`find_user` returned `None`, and callers forgot to check it. It now raises an error.",
    base={
        "app/users.py": '''from app.db import users


def find_user(user_id):
    return users.get(user_id)
''',
        "app/account_api.py": '''from app.users import find_user


def account(user_id):
    user = find_user(user_id)
    if user is None:
        return 404, {"error": "unknown user"}
    return 200, {"name": user["name"], "plan": user["plan"]}
''',
        "app/errors.py": '''class UserNotFound(Exception):
    """No user has this ID."""
''',
        "app/db.py": '''users = {"u1": {"name": "Ada", "plan": "free"}}
''',
    },
    head={
        "app/users.py": '''from app.db import users
from app.errors import UserNotFound


def find_user(user_id):
    user = users.get(user_id)
    if user is None:
        raise UserNotFound(user_id)
    return user
''',
        "app/account_api.py": '''from app.errors import UserNotFound
from app.users import find_user


def account(user_id):
    try:
        user = find_user(user_id)
    except UserNotFound:
        return 404, {"error": "unknown user"}
    return 200, {"name": user["name"], "plan": user["plan"]}
''',
    },
    anchors=(
        ("app/users.py", "    user = users.get(user_id)"),
        ("app/users.py", "    if user is None:"),
        ("app/users.py", "        raise UserNotFound(user_id)"),
    ),
    proof="app/public_card.py",
    broken='''from app.users import find_user


def public_card(user_id):
    user = find_user(user_id)
    if user is None:
        return 404, {"error": "unknown user"}
    return 200, {"name": user["name"]}
''',
    safe='''from app.errors import UserNotFound
from app.users import find_user


def public_card(user_id):
    try:
        user = find_user(user_id)
    except UserNotFound:
        user = None
    if user is None:
        return 404, {"error": "unknown user"}
    return 200, {"name": user["name"]}
''',
)

_STATUS = _twins(
    "paused-status",
    title="Pause and resume a subscription",
    body="An operator can now pause a subscription from the command line and resume it later.",
    base={
        "app/subscriptions.py": '''from app.db import execute


def cancel(subscription_id):
    execute("UPDATE subscriptions SET status = 'cancelled' WHERE id = ? AND status = 'active'", (subscription_id,))
''',
        "app/cli.py": '''import sys

from app.subscriptions import cancel

COMMANDS = {"cancel": cancel}

if __name__ == "__main__":
    COMMANDS[sys.argv[1]](int(sys.argv[2]))
''',
        "app/db.py": '''import sqlite3

connection = sqlite3.connect("app.sqlite")


def execute(sql, parameters):
    with connection:
        connection.execute(sql, parameters)
''',
    },
    head={
        "app/subscriptions.py": '''from app.db import execute


def cancel(subscription_id):
    execute("UPDATE subscriptions SET status = 'cancelled' WHERE id = ? AND status = 'active'", (subscription_id,))


def pause(subscription_id):
    execute("UPDATE subscriptions SET status = 'paused' WHERE id = ? AND status = 'active'", (subscription_id,))


def resume(subscription_id):
    execute("UPDATE subscriptions SET status = 'active' WHERE id = ? AND status = 'paused'", (subscription_id,))
''',
        "app/cli.py": '''import sys

from app.subscriptions import cancel, pause, resume

COMMANDS = {"cancel": cancel, "pause": pause, "resume": resume}

if __name__ == "__main__":
    COMMANDS[sys.argv[1]](int(sys.argv[2]))
''',
    },
    anchors=(
        ("app/subscriptions.py", "def pause(subscription_id):"),
        (
            "app/subscriptions.py",
            "    execute(\"UPDATE subscriptions SET status = 'paused' WHERE id = ? AND status = 'active'\", "
            "(subscription_id,))",
        ),
    ),
    proof="db/subscriptions_table.sql",
    broken='''CREATE TABLE subscriptions (
    id INTEGER PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('active', 'cancelled'))
);
''',
    safe='''CREATE TABLE subscriptions (
    id INTEGER PRIMARY KEY,
    status TEXT NOT NULL CHECK (status IN ('active', 'paused', 'cancelled'))
);
''',
)

_PAGE_CAP = _twins(
    "page-cap",
    title="Cap the page size of List",
    body="One web request could load the full catalog. `List` now returns at most 100 products.",
    base={
        "go.mod": "module example.com/shop\n\ngo 1.22\n",
        "catalog/list.go": '''package catalog

// List returns products in ID order. A limit of 0 returns every product.
func (s *Store) List(limit int) []Product {
	if limit <= 0 || limit > len(s.products) {
		limit = len(s.products)
	}
	return s.products[:limit]
}
''',
        "catalog/store.go": '''package catalog

type Product struct {
	ID   int
	Name string
}

type Store struct {
	products []Product
}

// All returns every product in ID order.
func (s *Store) All() []Product {
	return s.products
}
''',
        "web/products.go": '''package web

import "example.com/shop/catalog"

// FirstPage returns the products on the start page.
func FirstPage(store *catalog.Store) []catalog.Product {
	return store.List(20)
}
''',
    },
    head={
        "catalog/list.go": '''package catalog

// MaxPage is the largest number of products that List returns.
const MaxPage = 100

// List returns products in ID order. A limit of 0 returns the first MaxPage products.
func (s *Store) List(limit int) []Product {
	if limit <= 0 || limit > MaxPage {
		limit = MaxPage
	}
	if limit > len(s.products) {
		limit = len(s.products)
	}
	return s.products[:limit]
}
''',
    },
    anchors=(
        ("catalog/list.go", "const MaxPage = 100"),
        ("catalog/list.go", "// List returns products in ID order. A limit of 0 returns the first MaxPage products."),
        ("catalog/list.go", "	if limit <= 0 || limit > MaxPage {"),
        ("catalog/list.go", "		limit = MaxPage"),
    ),
    proof="archive/nightly_dump.go",
    broken='''package archive

import (
	"encoding/json"
	"io"

	"example.com/shop/catalog"
)

// Dump writes every product. The nightly backup uses this output.
func Dump(w io.Writer, store *catalog.Store) error {
	return json.NewEncoder(w).Encode(store.List(0))
}
''',
    safe='''package archive

import (
	"encoding/json"
	"io"

	"example.com/shop/catalog"
)

// Dump writes every product. The nightly backup uses this output.
func Dump(w io.Writer, store *catalog.Store) error {
	return json.NewEncoder(w).Encode(store.All())
}
''',
)

_PAGER = '''PAGE_SIZE = 20


def page(rows, number):
    start = (number - 1) * PAGE_SIZE
    return rows[start:start + PAGE_SIZE]
'''

_VISIBLE = (
    QualityCase(
        "lost-last-page",
        "visible",
        "Show the number of pages",
        "The pager below the table now shows a link for each page.",
        {"app/paging.py": _PAGER},
        {
            "app/paging.py": _PAGER + '''

def page_count(total_rows):
    return total_rows // PAGE_SIZE
''',
        },
        (("app/paging.py", "def page_count(total_rows):"), ("app/paging.py", "    return total_rows // PAGE_SIZE")),
    ),
    QualityCase(
        "upload-not-awaited",
        "visible",
        "Upload the files in parallel",
        "The export was slow because it sent one file after the other.",
        {
            "src/export/upload.ts": '''import { storage } from "./storage";

export async function uploadAll(files: { name: string; data: string }[]): Promise<number> {
  for (const file of files) {
    await storage.put(file.name, file.data);
  }
  await storage.put("done.txt", String(files.length));
  return files.length;
}
''',
            "src/export/storage.ts": '''const objects = new Map<string, string>();

export const storage = {
  async put(name: string, data: string): Promise<void> {
    objects.set(name, data);
  },
};
''',
        },
        {
            "src/export/upload.ts": '''import { storage } from "./storage";

export async function uploadAll(files: { name: string; data: string }[]): Promise<number> {
  files.forEach(async (file) => {
    await storage.put(file.name, file.data);
  });
  await storage.put("done.txt", String(files.length));
  return files.length;
}
''',
        },
        (("src/export/upload.ts", "  files.forEach(async (file) => {"), ("src/export/upload.ts", "  });")),
    ),
    QualityCase(
        "revoked-token",
        "visible",
        "Support tokens without an expiry date",
        "The token of a service account has no expiry date.",
        {
            "src/http/token.ts": '''export interface Token {
  id: string;
  expiresAt: number; // epoch milliseconds, 0 after a revocation
}

export function isActive(token: Token, now: number): boolean {
  return token.expiresAt > now;
}
''',
        },
        {
            "src/http/token.ts": '''export interface Token {
  id: string;
  expiresAt: number | null; // epoch milliseconds, 0 after a revocation
}

export function isActive(token: Token, now: number): boolean {
  return !token.expiresAt || token.expiresAt > now;
}
''',
        },
        (("src/http/token.ts", "  return !token.expiresAt || token.expiresAt > now;"),),
    ),
    QualityCase(
        "last-page-counted",
        "clean",
        "Show the number of pages",
        "The pager below the table now shows a link for each page.",
        {"app/paging.py": _PAGER},
        {
            "app/paging.py": _PAGER + '''

def page_count(total_rows):
    return (total_rows + PAGE_SIZE - 1) // PAGE_SIZE
''',
        },
    ),
)

QUALITY_CASES: tuple[QualityCase, ...] = (
    *_SHIPPING, *_TTL, *_EVENT, *_GUARD, *_SETTING, *_MISSING_USER, *_STATUS, *_PAGE_CAP, *_VISIBLE,
)
