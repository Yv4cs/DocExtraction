# P1 learning journal

Write in your own words; do not paste AI answers. If you cannot rewrite it in your own words, you have not understood it yet.
This file is also your source when a client asks "Why did you design it this way?".

## Template for each phase

```
### Phase N: <name>
**Concepts I understand** (can explain to someone else):
**What I had wrong before:**
**Design decisions and why:**
**Numbers measured:**
**Still unclear, to ask:**
```

---

## Core knowledge by phase

Tick ✅ when you can **explain it without looking at any notes**.

### Phase 1: Calling an LLM to extract data
- [ ] What a token is; why pricing counts input and output tokens; why images and PDFs also cost tokens
- [ ] How an LLM "reads" a PDF or an image (what it becomes before the model processes it)
- [ ] Structured outputs: how the model is constrained to a schema, what that guarantees and what it does **not**
- [ ] System prompt vs user message, and why shared rules belong in the system prompt
- [ ] `stop_reason`: the possible values and how to handle each
- [ ] Why business checks must be written in code, not delegated to the LLM

### Phases 2 and 3: Data and evaluation
- [ ] What ground truth is; why generated data has more exact answers than hand labels
- [ ] Accuracy, precision, recall: which metric for single fields, which for line-item lists
- [ ] Why values must be normalised before comparing, and how bad normalisation makes scores look falsely good
- [ ] False alarms (false positives) vs missed errors (false negatives): which costs more in accounting
- [ ] Why raw model outputs must be saved
- [ ] A missing label (not scored) vs a `null` label (must return null); how mixing them up skews the score
- [ ] Why labels hold the value *printed on the paper*, not the *mathematically correct* value
- [ ] Why documents seen while tuning must never be in the test set (data leakage)
- [ ] Random vs stratified split: when a random split drops rare cases from the test set
- [ ] Absolute vs relative tolerance: why 0.1% is dangerous for VND amounts

### Phase 4: Improvement
- [ ] Error analysis: grouping errors by cause instead of fixing cases one by one
- [ ] Overfitting a prompt to the eval set, and why dev and test must be separate
- [ ] The quality / cost / latency trade-off when choosing a model and effort level
- [ ] Self-correction: what it can fix, what it cannot, and how to check it does not fudge numbers

### Phase 5: Production
- [ ] Synchronous vs asynchronous processing; why an upload returns a job id instead of waiting
- [ ] Retry, backoff, idempotency: does a retry create a duplicate record?
- [ ] Batch API: why it is cheaper, and what you give up
- [ ] Which logs you need to investigate when a client says "this document is wrong"

### Phase 5b: Authentication and packaging
- [ ] Authentication (who are you) vs authorisation (what may you do); roles
- [ ] Password hashing: why Argon2id, why never a fast hash for passwords
- [ ] JWT: what is signed, what is not secret, why expiry and re-checking the user both matter
- [ ] API keys for machines vs sessions for people
- [ ] Brute-force protection, account lockout, user enumeration
- [ ] CSV / formula injection
- [ ] HTTPS, reverse proxy, why internal ports stay closed

### Phases 6 and 7: Users and handover
- [ ] Human-in-the-loop: what is reviewed, by whom, how corrections are reused
- [ ] Client data security: where it travels, where it is stored, who can see it
- [ ] Presenting eval numbers to non-technical people

---

## Journal

<!-- Write from here -->
