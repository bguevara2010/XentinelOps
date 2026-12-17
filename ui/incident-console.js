"use strict";

const element = (id) => document.getElementById(id);
let credential = "";
let openedId = "";
let busy = false;
let reviewerName = "";
let displayedProposal = null;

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

function renderModelUsage(usage) {
    const measured = usage.measured_total_tokens;
    element("model-token-total").textContent = measured === null
        ? "Measured tokens unavailable."
        : `Measured tokens: ${measured} · Input: ${usage.measured_input_tokens ?? "unavailable"} · Output: ${usage.measured_output_tokens ?? "unavailable"}`;
    const budget = usage.output_budget;
    element("model-output-budget").textContent =
        `Output-token budget: ${budget.limit} · Confirmed: ${budget.confirmed} · Reserved: ${budget.reserved} · Remaining: ${budget.remaining}`;
    const cost = usage.inference_cost;
    const costText = cost.status === "complete" ? `$${cost.total_usd}`
        : cost.status === "incomplete" ? "Incomplete" : "Not applicable";
    element("model-estimated-cost").textContent = [
        `Estimated inference cost (USD): ${costText}`,
        ...(cost.status !== "not_applicable" ? [
            `Input: ${cost.input_usd === null ? "unavailable" : `$${cost.input_usd}`}`,
            `Output: ${cost.output_usd === null ? "unavailable" : `$${cost.output_usd}`}`,
        ] : []),
    ].join(" · ");
    element("model-tariffs").replaceChildren(...cost.calls.flatMap(({tariff, reason}) => {
        if (tariff) {
            return [text("li", `${tariff.provider} / ${tariff.model} / ${tariff.region}: `
                + `$${tariff.input_usd_per_million} input and $${tariff.output_usd_per_million} output per million tokens `
                + `· Effective ${tariff.effective_from} · ${tariff.source}`
                + (reason === "missing_tokens" ? " · Token usage incomplete" : ""))];
        }
        return reason === "missing_tariff" ? [text("li", "Tariff unavailable for a model call.")] : [];
    }));
    element("model-calls").replaceChildren(...usage.calls.map((call) => text("li", [
        call.operation === "incident_chat" ? "Investigation chat" : "Fallback summary",
        `${call.provider} / ${call.model}${call.simulated ? " (simulated)" : ""}`,
        call.outcome,
        ...(call.provider === "ollama" ? ["Local inference · API cost not applicable"] : []),
        `Input: ${call.input_tokens ?? "unavailable"}`,
        `Output: ${call.output_tokens ?? "unavailable"}`,
        call.latency_ms === null ? "Latency unavailable" : `${call.latency_ms.toFixed(2)} ms`,
    ].join(" · "))));
}

function render(data) {
    const item = data.incident;
    element("report").textContent = item.report;
    element("investigation").textContent = `Investigation status: ${item.status} · Service: ${item.affected_service}`;
    element("evidence").textContent = JSON.stringify(item.evidence, null, 2);
    renderModelUsage(item.model_usage);
    const fallbackStatus = item.fallback_summary?.status;
    const fallbackMessages = {
        mcp_failed: "Direct MCP did not provide verified evidence. The summary model was not called.",
        failed: "The fallback summary is unavailable. The verified diagnosis is shown below.",
        budget_exhausted: item.fallback_summary?.budget_reason,
    };
    const fallbackFeedback = element("fallback-summary-feedback");
    const message = fallbackMessages[fallbackStatus];
    fallbackFeedback.textContent = message ?? "";
    fallbackFeedback.hidden = !message;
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
    const canPreview = data.role === "reviewer";
    reviewerName = canPreview ? data.identity : "";
    element("proposal-tools").hidden = !canPreview;
    element("proposal-role").textContent = canPreview ? "" : "A reviewer credential is required.";
    element("proposal-role").hidden = canPreview;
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
        element("proposal-id").value = "";
        element("change-text").value = "";
        element("proposal-feedback").textContent = "";
        renderProposal(null);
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
        renderModelUsage(result.model_usage);
        element("chat-sources").replaceChildren(...result.sources.map(
            (source) => text("li", `Source: ${source.label}`)
        ));
    } catch (error) {
        if (openedId === incidentId) element("chat-answer").textContent = error.message;
    } finally {
        element("ask-button").disabled = false;
    }
});

function renderProposal(proposal) {
    displayedProposal = proposal;
    element("approve-change").hidden = !proposal || proposal.status !== "pending"
        || !reviewerName || reviewerName === proposal.requested_by;
    const publication = proposal?.publication;
    element("publish-change").hidden = !proposal || proposal.status !== "approved"
        || reviewerName !== proposal.approval?.approved_by || Boolean(publication);
    element("proposal-publication").hidden = !publication;
    const pr = element("proposal-pr");
    pr.textContent = publication ? `Open draft PR #${publication.number}` : "";
    if (publication) pr.href = publication.url;
    else pr.removeAttribute("href");
    const details = element("proposal-details");
    const diff = element("proposal-diff");
    details.hidden = diff.hidden = !proposal;
    if (!proposal) {
        details.textContent = diff.textContent = "";
        return;
    }
    element("proposal-id").value = proposal.proposal_id;
    const target = proposal.target;
    details.textContent = [
        `Requested by: ${proposal.requested_by}`,
        `Target: ${target.kind} ${target.namespace}/${target.name} · ${target.replicas} replicas`,
        `Manifest: ${proposal.path}`,
        `Base SHA: ${proposal.base_sha}`,
        `Diff SHA-256: ${proposal.diff_sha256}`,
        `Validations: ${proposal.validations.join(", ")}`,
        `Status: ${proposal.status}`,
        ...(proposal.approval ? [
            `Approved by: ${proposal.approval.approved_by}`,
            `Approved at: ${proposal.approval.approved_at}`,
            `Approved base SHA: ${proposal.approval.base_sha}`,
            `Approved diff SHA-256: ${proposal.approval.diff_sha256}`,
        ] : []),
    ].join("\n");
    diff.textContent = proposal.diff;
}

for (const [formId, preview] of [["propose", true], ["read-proposal", false]]) {
    element(formId).addEventListener("submit", async (event) => {
        event.preventDefault();
        if (busy) return;
        const incidentId = openedId;
        const base = `/console/incidents/${incidentId}/infrastructure-proposals`;
        const button = event.submitter;
        button.disabled = true;
        renderProposal(null);
        element("proposal-feedback").textContent = "";
        try {
            const proposal = preview
                ? await api(base, "POST", {request: element("change-text").value.trim()})
                : await api(`${base}/${encodeURIComponent(element("proposal-id").value.trim())}`);
            if (openedId !== incidentId || busy) return;
            renderProposal(proposal);
            element("proposal-feedback").textContent = preview ? "Preview saved." : "Saved preview loaded.";
        } catch (error) {
            if (openedId === incidentId && !busy) element("proposal-feedback").textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
}

element("approve-change").addEventListener("click", async (event) => {
    const proposal = displayedProposal;
    const incidentId = openedId;
    const button = event.currentTarget;
    if (busy || !proposal || button.disabled) return;
    button.disabled = true;
    element("proposal-feedback").textContent = "";
    const path = `/console/incidents/${incidentId}/infrastructure-proposals/${proposal.proposal_id}`;
    const stillDisplayed = () => !busy && openedId === incidentId && displayedProposal === proposal;
    try {
        const approved = await api(`${path}/approve`, "POST", {
            base_sha: proposal.base_sha, diff_sha256: proposal.diff_sha256,
        });
        if (stillDisplayed()) {
            renderProposal(approved);
            element("proposal-feedback").textContent = "Change approved.";
        }
    } catch (error) {
        const saved = await api(path).catch(() => null);
        if (stillDisplayed()) {
            if (saved) renderProposal(saved);
            element("proposal-feedback").textContent = error.message;
        }
    } finally {
        button.disabled = false;
    }
});

element("publish-change").addEventListener("click", async (event) => {
    const proposal = displayedProposal;
    const incidentId = openedId;
    const button = event.currentTarget;
    if (busy || !proposal || button.disabled) return;
    button.disabled = true;
    button.textContent = "Publishing…";
    element("proposal-feedback").textContent = "Publishing draft PR to GitHub…";
    const path = `/console/incidents/${incidentId}/infrastructure-proposals/${proposal.proposal_id}`;
    const stillDisplayed = () => !busy && openedId === incidentId && displayedProposal === proposal;
    try {
        const published = await api(`${path}/publish`, "POST");
        if (stillDisplayed()) {
            renderProposal(published);
            element("proposal-feedback").textContent = "";
        }
    } catch (error) {
        if (stillDisplayed()) element("proposal-feedback").textContent = error.message;
    } finally {
        button.textContent = "Publish draft PR";
        button.disabled = false;
    }
});
