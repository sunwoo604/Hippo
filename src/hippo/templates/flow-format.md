A flow, as JSON (a draft holds one flow or a list):

```json
[
  {
    "name": "place-order",
    "title": "Place an order",
    "trigger": "The customer clicks Pay on /checkout",
    "steps": [
      {"action": "CheckoutPage.submit calls useCreateOrder()",
       "where": "web/src/checkout/CheckoutPage.tsx"},
      {"action": "Builds the order request from the cart",
       "where": "web/src/api/orders.ts:buildOrder"},
      {"action": "Sends it with an idempotency key",
       "where": "web/src/api/orders.ts:createOrder",
       "boundary": {"gate": "POST /api/orders", "kind": "http",
                    "via": "nginx gateway, bearer token",
                    "counterpart": "feature:orders",
                    "expected": ["201 with the order id", "402 payment declined",
                                 "409 the cart changed"]}},
      {"action": "Scores the order for fraud before charging",
       "feature": "fraud-check", "flow": "fraud-check/score-order"},
      {"action": "On 201, routes to the confirmation page",
       "where": "web/src/checkout/CheckoutPage.tsx"}
    ],
    "result": "The customer sees the order confirmation page",
    "failures": ["402: shows the payment error banner", "409: reloads the cart"]
  }
]
```

- **Which flows:** for a journey feature, one flow per distinct thing it does
  (sign in, sign out, reset password). For a component, one flow per thing
  it does when called; its trigger says who calls it.
- **trigger:** who or what starts it: a person, a scheduled job, a webhook,
  a queue message, another feature.
- **steps,** in the order they happen. `action`: one line on what happens.
  `where`: the file, optionally with `:symbol` (a function, class or
  constant name, never a line number: line numbers go stale). `feature`: the feature whose
  code does this step, when it isn't this one. `flow`: the flow holding this
  step's detail (`name` within this feature, or `slug/name`); point to it
  instead of repeating its steps.
- **One step, one actor, one action.** A step's `where` and `feature` must
  belong to the same code. If this feature builds a request and another
  feature sends it, those are two steps. Never describe the same action
  twice (for example "validates" in one step and "checks the rules" in the
  next): put the detail in one step.
- **boundary:** add it to every step that leaves the current process: a call
  to another service or through a gateway, a queue or event, a webhook, a
  database or storage, a vendor SDK, a subprocess.
  - `gate`: the exact door (route, RPC method, topic, table, SDK call).
  - `kind`: http, grpc, graphql, websocket, queue, event, webhook, database,
    storage, sdk, cli, ipc or other.
  - `via`: optional, how it travels (gateway, auth, sync or async, retries).
  - `counterpart`: `feature:<slug>` whenever the code on the other side
    belongs to another registered feature (a shared store or log that a
    feature owns counts). A store this feature owns itself: name it and add
    "(owned by this feature)". Anything else: name it and add "(outside
    this repo)".
  - `expected`: what the other side gives back, success and failure cases.
    When it is outside this repo, write what this repo's code expects and
    handles (status codes, timeouts, retries); never invent its behaviour.
- **result** and **failures:** the outcome, and what happens when it goes
  wrong (each failure in one line).
- A feature with no runtime behaviour (for example `platform`) may have no
  flows.
