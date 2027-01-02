# How the homelab AI fits together

Four small diagrams: the chat inside the home, what reaches the internet
(and what each outside service gets), the cluster helpers (HolmesGPT and
the Claude agent), and one question that needs a web search, step by step.

Details: [librechat.md](librechat.md) (chat, artifacts, search, documents,
what stays at home), [sandbox.md](sandbox.md) (code and web tools),
[llama-cpp-gpu.md](llama-cpp-gpu.md) (the GPU server),
[claude-agent.md](claude-agent.md).

## 1. The chat, inside the home

```mermaid
flowchart TB
  you["You: browser or phone<br/>on the home network"]
  gw["Envoy gateway<br/>*.homelab.home"]
  art["Artifact previews<br/>sandpack, *-preview"]

  subgraph lcpod["LibreChat pod: ai.homelab.home"]
    lc["LibreChat<br/>chats, tools, approvals"]
    sb["Sandbox sidecar<br/>runs the model's code<br/>with no network"]
  end

  subgraph gpu["GPU: RX 470"]
    llm["llama.cpp<br/>qwen3.5-4b / 9b, gpt-oss-20b, qwen4-35b-a3b"]
  end

  subgraph data["Home volumes"]
    mongo[("MongoDB<br/>chats, memory")]
    meili[("Meilisearch<br/>old-chat search")]
    up[("Uploads<br/>photos, files")]
  end

  subgraph docs["Documents"]
    rag["RAG API"]
    tei["Embeddings<br/>on CPU"]
    pg[("pgvector")]
  end

  you --> gw
  gw --> lc
  gw --> art
  lc --> llm
  lc <--> sb
  lc --> data
  sb --> up
  lc --> rag
  rag --> tei
  rag --> pg
```

- Everything you type, upload or get back stays here: the model is
  llama.cpp on the home GPU, and chats, files, memory notes, the search
  index and document pieces live on home volumes.
- The sandbox's code has no network at all: it works on the chat's files
  and hands results back to LibreChat.

## 2. What reaches the internet

```mermaid
flowchart TB
  subgraph home["Home"]
    you["Your browser"]
    sb["Sandbox sidecar"]
    subgraph sbns["Sandbox namespace<br/>internet only, can't reach home"]
      fetch["Fetcher"]
      searx["SearXNG"]
    end
    models["llama.cpp and<br/>embeddings server"]
  end

  subgraph out["Outside"]
    zoho["Zoho"]
    cdn["Tailwind and npm CDNs"]
    web["Search engines,<br/>websites, PyPI"]
    hf["Hugging Face"]
  end

  you -- "sign-in only" --> zoho
  you -- "artifact styles and<br/>libraries, no content" --> cdn
  sb -- "only after you approve" --> fetch
  sb -- "only after you approve" --> searx
  fetch -- "addresses, package names" --> web
  searx -- "search words" --> web
  models -- "model downloads,<br/>files in" --> hf
```

- Only three sandbox tools reach the internet (web search, fetch a page,
  install a Python package), each after you approve the exact words or
  addresses on a card, and never in chats that hold your files.
- The rest carries no chat content: the Zoho login, model downloads, and
  the Tailwind and npm files your browser loads for artifact previews.
- The Claude agent is the one other way out, and it does carry cluster
  details: see the next diagram.

## 3. Cluster helpers

```mermaid
flowchart TB
  phone["You: Claude app,<br/>anywhere"]

  subgraph home["Home cluster"]
    agent["Claude agent<br/>read-only, no Secrets"]
    holmes["HolmesGPT<br/>read-only"]
    k8s["Kubernetes API"]
    prom["Prometheus"]
    llm["llama.cpp on the GPU<br/>qwen3.5-4b"]
  end

  subgraph out["Outside"]
    anth["Anthropic<br/>Claude Remote Control"]
  end

  phone <--> anth
  anth <-- "questions and answers,<br/>cluster details it reads" --> agent
  agent --> k8s
  agent -- "log questions" --> holmes
  holmes --> k8s
  holmes --> prom
  holmes --> llm
```

- HolmesGPT reads pods, logs, events and metrics and asks the local model,
  so that data stays at home. Only the Claude agent calls it.
- The Claude agent is how you ask about the cluster while away. It runs
  Claude, so what it reads (names, states, the HolmesGPT answers) goes to
  Anthropic. It can't read Secrets or change anything; fixes go through
  pull requests.
- HolmesGPT and the chat share the one GPU and wait for each other.

## 4. One question that needs the web

"What's the latest Talos release?" asked of the Homelab assistant in a chat
with no files:

```mermaid
sequenceDiagram
  autonumber
  actor You
  participant LC as LibreChat
  participant LLM as llama.cpp (GPU)
  participant SB as Sandbox
  participant SX as SearXNG
  participant Net as Search engines

  You->>LC: question
  LC->>LLM: question, memory notes, tool list
  LLM-->>LC: call web_search "Talos latest release"
  LC->>You: approval card with the exact words
  You->>LC: approve (or edit, or reject)
  LC->>SB: web_search
  SB->>SX: search words only
  SX->>Net: search words, from the home's address
  Net-->>SX: results
  SX-->>SB: titles, links, snippets
  SB-->>LC: results
  LC->>LLM: results
  LLM-->>LC: answer, or another tool call
  LC-->>You: answer
```

- Steps 4-5: LibreChat, not the model, stops every outside call until you
  approve it. Reading a page (`fetch_urls`) or installing a package asks
  the same way.
- Without a web tool (or in a chat with your files) the flow is only
  steps 1-2, 13 and 14: nothing leaves the cluster.
