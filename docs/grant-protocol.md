# Four-phase grants

`first_ready` selects the first nonzero Level in priority order. Its result is a one-based
index, with zero reserved for no candidate. Sustained higher-priority traffic can starve later
recipients. `hold_grant` also accepts an independently computed scalar candidate.

```python
from factorio_circuit import Circuit
from factorio_circuit.protocols import first_ready, hold_grant

circuit = Circuit("dispatch")
request = circuit.input("request")
choice = first_ready([circuit.input("left"), circuit.input("right")])
owner = hold_grant(circuit, request, choice)
circuit.output("grant", owner)
```

1. The sender raises request and keeps it high until it observes a nonzero grant.
2. The arbiter waits for a nonzero candidate. The first sampled winner owns the grant.
   Later readiness changes leave ownership unchanged.
3. After observing the grant, the sender lowers request.
4. The arbiter clears the grant. The sender observes zero before starting another request.

The receiver treats a continuous grant as one transaction. Grant identifies ownership only.
A recipient that needs time to capture a payload must signal capture before the sender releases
the request. Payload storage, acknowledgement of capture, and job completion are separate concerns.

The grant is a Level. At a logical reaction the circuit reads the current owner and updates
one FreezeReg for the next reaction. The register starts at zero.

| Request | Current grant | Next grant |
| --- | --- | --- |
| Zero | Any | Zero |
| Nonzero | Zero | Sampled candidate |
| Nonzero | Nonzero | Current grant |

A reaction can span several physical ticks. Keep readiness asserted until the grant is observed
if a recipient commits to accepting an offer. Inputs on separate physical paths can settle at
different times. Keep priorities stable through sampling when the choice matters. A short pulse
can be missed. The protocol makes no assumption about the duration of a reaction.

See `tests/integration/test_grant_protocol.py` for logical histories and a closed-loop physical
run with delayed availability, a busy winner, and a second transaction.

## Capturing a packet

Use `capture_packet` at the recipient. Each field is a pair of Level expressions containing
a vector and a scalar validity flag. This example extends the dispatch circuit above.

```python
from factorio_circuit.protocols import capture_packet

packet = capture_packet(
    circuit,
    owner == 1,
    [
        (circuit.signals("header"), circuit.input("header_valid")),
        (circuit.signals("body"), circuit.input("body_valid")),
    ],
)
circuit.output("ack", packet.acknowledged)
circuit.output("saved_header", packet.fields[0])
circuit.output("saved_body", packet.fields[1])
```

Selection and each valid flag can arrive in any order. The sender must ensure that **each vector
is stable at the receiver before its own valid flag rises**. Account for transport skew within
each pair. An empty vector with a high valid flag replaces the previous contents with an empty
vector. No signal lane is reserved inside a field.

1. Present the fields and raise request. Hold selection and every asserted field through receipt.
2. On the first reaction with selection and every valid flag high, the receiver writes all fields
   together and sets acknowledgement. This is one capture even if the sender sees a delayed reply.
3. After observing acknowledgement, lower request and all valid flags. They can fall in any order.
   The stored fields remain available. Acknowledgement falls only after the receiver samples
   selection and every flag low.
4. Wait for the grant and acknowledgement to return to zero before the next transfer. For a shared
   bus ensure the low interval reaches **all** candidate receivers before reuse. An unselected
   receiver cannot acknowledge clearing a stale valid flag. Use bounded propagation or a separate
   release barrier when fan-out paths have different delays.

The receiver uses one FreezeReg per vector and one for acknowledgement. It has one storage slot.
Use readiness to protect an occupied slot until the consumer can accept a replacement. Receipt
confirms capture. Job completion needs its own signal.

The atomic update applies at logical reactions. Physical output phases can differ. Account for
phase and path differences before reading the saved fields from another module. The default
sampling policy is used by the [physical probes](../benchmarks/README.md#packet-capture).

## Connected recipients

`dispatch_packet(circuit, request, ready, fields)` joins the priority grant and
a capture slot for each ready input. All slots sample the same fields. The
one-based `owner` selects `recipients[owner - 1]` when nonzero. The shared
`acknowledged` count sums the local receipts. Under the four-phase contract
at most one slot acknowledges at a time.

Hold the complete packet through the shared receipt. Start a consumer once on
its local rising receipt and keep its readiness low until completion. Other
consumers may run concurrently. Before the next request, observe both shared
receipt and owner low and allow all valid lines to clear at every recipient.
The [array test](../tests/integration/test_packet_array.py) leaves an extra
state period low after both outputs clear. It assumes one jointly compiled
circuit with no extra external delay between slots. Allow additional settling
time or use a release barrier if connecting separately clocked modules.

The [benchmark](../benchmarks/packet_array.py) exposes local data and receipts
for observation. The sender and consumer completion logic are external.
