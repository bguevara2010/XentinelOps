"use strict";

const element = (id) => document.getElementById(id);
let credential = "";
let openedId = "";
let busy = false;

function text(tag, value) {
    const node = document.createElement(tag);
    node.textContent = value;
    return node;
}

function draftMarkdown(markdown) {
    const fragment = document.createDocumentFragment();
    let list = null;
    for (const line of markdown.split("\n")) {
        if (line.startsWith("- ")) {
            if (!list) {
                list = document.createElement("ul");
                fragment.append(list);
            }
            list.append(text("li", line.slice(2)));
            continue;
        }
        list = null;
        if (line.startsWith("## ")) {
            fragment.append(text("h3", line.slice(3)));
        } else if (line.startsWith("# ")) {
            fragment.append(text("h3", line.slice(2)));
        } else if (line.startsWith("> ")) {
            fragment.append(text("blockquote", line.slice(2)));
        } else if (line.trim()) {
            fragment.append(text("p", line));
        }
    }
    return fragment;
}

async function api(path, method = "GET", payload) {
    const response = await fetch(path, {
        method,
        headers: {Authorization: `Bearer ${credential}`, ...(payload ? {"Content-Type": "application/json"} : {})},
        body: payload ? JSON.stringify(payload) : undefined,
        cache: "no-store",
    });
    if (response.status === 401) {
        credential = "";
        throw new Error("Enter a valid bearer credential.");
    }
    if (!response.ok) {
        const body = await response.json().catch(() => null);
        throw new Error(typeof body?.detail === "string" ? body.detail : `Request failed (HTTP ${response.status}).`);
    }
    return response.json();
}

function render(data) {
    const item = data.incident;
    element("report").textContent = item.report;
    element("investigation").textContent = `Investigation status: ${item.status} · Service: ${item.affected_service}`;
    element("evidence").textContent = JSON.stringify(item.evidence, null, 2);
    element("diagnosis").textContent = item.diagnosis ? JSON.stringify(item.diagnosis, null, 2) : "No diagnosis recorded.";
    const references = document.createDocumentFragment();
    for (const reference of item.knowledge_context?.fragments ?? []) {
        references.append(text("h3", `${reference.title} · ${reference.section}`));
        references.append(text("p", `${reference.path} · Score ${reference.score.toFixed(3)}`));
        if (reference.rca) {
            references.append(text("p", `Incident ${reference.rca.incident_id} · ${reference.rca.incident_date}`));
        }
        references.append(text("p", reference.text));
    }
    if (item.github_correlation) {
        references.append(text("pre", JSON.stringify(item.github_correlation, null, 2)));
    }
    if (!references.childNodes.length) references.append(text("p", "No references recorded."));
    element("references").replaceChildren(references);

    const approval = item.rca_approval;
    element("approval").textContent = approval ? "Approved" : "Awaiting approval";
    const publication = {
        published: "Published in RAG",
        not_published: "Not published in RAG",
        unavailable: "RAG publication could not be verified",
    };
    element("publication").textContent = publication[data.publication];
    const details = element("approval-details");
    details.hidden = !approval;
    details.textContent = approval ? [
        `Reviewer: ${approval.approved_by ?? "Not recorded"}`,
        `Approved at: ${approval.approved_at}`,
        `Draft SHA-256: ${approval.draft_sha256 ?? "Not recorded"}`,
    ].join("\n") : "";
    element("approve").hidden = data.role !== "reviewer" || !item.rca_markdown || Boolean(approval);
    element("draft").replaceChildren(
        item.rca_markdown ? draftMarkdown(item.rca_markdown) : text("p", "No RCA draft recorded.")
    );
    element("incident").hidden = false;
}

async function run(action) {
    if (busy) return;
    busy = true;
    element("open-button").disabled = true;
    element("approve").disabled = true;
    element("feedback").textContent = "";
    try {
        await action();
    } catch (error) {
        element("incident").hidden = true;
        element("feedback").textContent = error.message;
    } finally {
        busy = false;
        element("open-button").disabled = false;
        element("approve").disabled = false;
    }
}

element("open").addEventListener("submit", (event) => {
    event.preventDefault();
    run(async () => {
        const input = element("credential");
        if (input.value.trim()) credential = input.value.trim();
        input.value = "";
        element("question").value = "";
        element("chat-answer").textContent = "";
        element("chat-sources").replaceChildren();
        openedId = encodeURIComponent(element("incident-id").value.trim());
        render(await api(`/console/incidents/${openedId}`));
    });
});

element("approve").addEventListener("click", () => run(async () => {
    await api(`/incidents/${openedId}/rca/approve`, "POST");
    render(await api(`/console/incidents/${openedId}`));
    element("feedback").textContent = "RCA approved.";
}));


element("ask").addEventListener("submit", async (event) => {
    event.preventDefault();
    if (busy || element("ask-button").disabled) return;
    const incidentId = openedId;
    const question = element("question").value.trim();
    if (!question) return;
    element("ask-button").disabled = true;
    element("chat-answer").textContent = "";
    element("chat-sources").replaceChildren();
    try {
        const result = await api(`/console/incidents/${incidentId}/ask`, "POST", {question});
        if (openedId !== incidentId) return;
        element("chat-answer").textContent = result.answer;
        element("chat-sources").replaceChildren(...result.sources.map(
            (source) => text("li", `Source: ${source.label}`)
        ));
    } catch (error) {
        if (openedId === incidentId) element("chat-answer").textContent = error.message;
    } finally {
        element("ask-button").disabled = false;
    }
});
