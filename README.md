# Snapshot Custody

Snapshot Custody is a local municipal inventory backup exercise. It captures UTF-8 fixtures, records a SHA-256 digest for each file, and can verify or stage the contents. Staging creates a fresh directory and never changes the working inventory. The example records are fictional.

```sh
python3 snapshot.py --store .demo capture examples district-drill
python3 snapshot.py --store .demo verify SNAPSHOT_ID
python3 snapshot.py --store .demo stage SNAPSHOT_ID ./staged-drill
```

The commands use the Python standard library. Capturing and staging a valid copy does not make it the authoritative inventory. The baseline makes no decisions about operational cutover, entitlements, or future service.

## Recovery desk and cabinet post (`relief/`)

A power outage can leave an inventory table, pickup flow ledger and closure
receipts that each come from different real points in time. The snapshot tool
only proves the staged bytes are intact; the `relief` package turns those
verified files into operational decisions without ever writing back into the
staged directory.

* `relief/recovery.py` — the recovery desk. It reconciles a staged directory
  at a selected point in time (`--as-of`) into a cabinet-opening packet that
  states, per order, which deductions are already counted and which
  ticket-holding pickups are still open:
  * `verified_collected` — stock deducted **and** a trusted, same-warehouse
    collection receipt exists;
  * `receipt_pending_deduct` — collection receipt received, stock not yet
    deducted;
  * `deduct_pending_receipt` — stock deducted, offline collection receipt not
    written back;
  * `ticket_open` — number issued with complete trusted paper, holder has not
    collected;
  * `needs_review` — conflicting/untrusted evidence or a collection receipt
    aimed at another warehouse. Such a real pickup is never certified.
* `relief/cabinet.py` — the cabinet post. It owns physical arrivals, returns
  to stock, pickup applications and on-site holder confirmation, and produces
  real stock changes plus an append-only history and tickets. A verified or
  under-review real collection can never deduct stock a second time; one
  manifest can never back two tickets; physical stock that is not on site
  cannot be handed out against a paper balance.

### Selectable service

* **Cutover (`--service cutover`)** opens at the latest point where both
  parties left trusted closure receipts (`common_close`). Verified old
  balances are kept; orders whose vouchers trail that point are refused on
  the old window and must be re-booked (`rebook`) into an actual later window.
* **Continuation (`--service continuation`)** consumes trusted outbound
  vouchers one order at a time along the pre-outage numbering sequence; the
  last complete-voucher orders keep their early pickup window. Lost tickets
  are reissued only when records distinguish an issued number from a real
  collection (`lost`, then `reissue`); without that distinction the
  continuation guarantee is refused.

Each cabinet run files a re-openable responsibility note (`note`).

### CLI walk-through

```sh
# Recovery desk: build the packet and answer a holder's question.
python3 -m relief.cli packet ./staged-drill --warehouse WH-A --out packet.json
python3 -m relief.cli inquire ./staged-drill --item lighting

# Cabinet post: open, apply, hand over, inspect history.
python3 -m relief.cli open packet.json ./run/cab --service continuation
python3 -m relief.cli apply ./run/cab YI --holder
python3 -m relief.cli pickup ./run/cab T0001
python3 -m relief.cli history ./run/cab
python3 -m relief.cli note ./run/cab "responsibility statement for the next shift"
```

### Drills and tests

`drills/` contains four scenarios: the normal two-order warehouse, a variant
whose collection receipt points at a same-numbered sibling warehouse, a
short-physical-stock variant, a cutover-only warehouse and a continuation
warehouse. Run the suite (31 tests, standard library only):

```sh
python3 -m unittest discover -s tests -v
```
