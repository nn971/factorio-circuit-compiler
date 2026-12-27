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
