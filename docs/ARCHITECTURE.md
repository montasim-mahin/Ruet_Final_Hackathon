# Golden Hour: Architecture

## 1. The Parts

```mermaid
flowchart LR
    City["Byte City<br/>Test Runner or Evaluator"] -->|"POST /events"| API["main.py<br/>save the event, answer 200"]
    API --> DB[("SQLite<br/>events, cases, steps, outbox")]
    API --> Engine["engine.py<br/>which case is this about?"]
    Engine --> Flow["case_flow.py<br/>advance_case: what is missing now?"]
    Flow --> Tracer["tracer.py<br/>where is the stolen money?"]
    Flow --> Assess["assess.py<br/>is the receiver honest?"]
    Flow --> Rules["bank_rules.py<br/>what does this bank need?"]
    Engine & Assess & Flow -->|"understand, weigh, read rules"| LLM["llm.py<br/>Gemini"]
    Flow --> Actions["actions.py<br/>outbox"]
    Actions & Tracer & Assess --> Client["city_client.py<br/>8 requests a second, writes first"]
    Client --> City
    DB --> Portal["portal_routes.py<br/>who may see what"] --> Web["React<br/>admin panel, bank portal"]
    Web -->|"Test the AI"| Lab["lab.py<br/>simulated city and banks"] <--> Engine
```

Gemini reads and weighs. Only code decides amounts, rules and requests.

## 2. A Theft Report

```mermaid
sequenceDiagram
    participant C as Byte City
    participant E as Engine
    participant G as Gemini
    C->>E: MESSAGE
    E-->>C: 200 (saved first)
    E->>G: What is this about?
    E->>C: Open a case, trace the transfers
    alt Nothing speaks against the report
        E->>C: REQUEST_FREEZE (stolen amount, document, evidence)
    else They dealt before, or the receiver is an old shop
        E->>C: ASK_CALLER how it happened
        C-->>E: The caller's answer
        E->>G: Story against records
        Note over E: THEFT: freeze. NOT_THEFT: reject. UNSURE: no freeze
    end
    C-->>E: ACTION_RESULT
    opt Refused
        E->>C: Get the missing proof, ask again
    end
    opt RULE_CHANGE
        E->>G: Read the new document
        E->>C: CONFIRM_FREEZE under the new document
    end
    E->>C: Close the case shortly before the run ends
```

## 3. When Things Go Wrong

```mermaid
flowchart TD
    Twice["The same event again"] --> Known["Known by run and number: ignored"]
    Timeout["No answer from a bank"] --> Unknown["Action marked UNKNOWN"] --> Look["Look in the run for it. Only if it isn't there, send it again with the same key"]
    Restart["Backend restarted"] --> Saved["Finish the saved events"] --> Inbox["Take missed events from the inbox"] --> Advance["advance_case for every open case"]
    Busy["Gemini is busy"] --> Backoff["Wait and retry, next key, backup model"] --> Plain["Still nothing: simple keyword reading; doubtful reports freeze nobody"]
```
