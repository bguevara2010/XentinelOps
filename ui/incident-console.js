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
    const session = credential;
    const response = await fetch(path, {
        method,
        headers: {Authorization: session.startsWith("Basic ") ? session : `Bearer ${session}`, ...(payload ? {"Content-Type": "application/json"} : {})},
        body: payload ? JSON.stringify(payload) : undefined,
        cache: "no-store",
    });
    if (session !== credential) throw new Error("The demo session changed.");
    if (response.status === 401) {
        if (credential) lockWorkspace();
        element("operator-login-status").textContent = "Check your sign-in credentials.";
        throw new Error("Check your sign-in credentials.");
    }
    if (!response.ok) {
        const body = await response.json().catch(() => null);
        const error = new Error(typeof body?.detail === "string" ? body.detail : `Request failed (HTTP ${response.status}).`);
        error.status = response.status;
        throw error;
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

function renderDiagnosis(item) {
    const diagnosis = item.diagnosis;
    const panel = element("diagnosis");
    const details = element("diagnosis-technical");
    details.hidden = !diagnosis;
    details.open = false;
    element("diagnosis-json").textContent = diagnosis ? JSON.stringify(diagnosis, null, 2) : "";
    const observed = diagnosis?.observed;
    if (observed?.verified) {
        const name = `${observed.namespace}/${observed.deployment}`;
        const heading = observed.available_replicas === 0
            ? `${name} had no available replicas.`
            : `${name} had ${observed.available_replicas} available of ${observed.desired_replicas} desired replicas.`;
        const impact = observed.available_replicas !== 0
            ? "This is the deployment state at the time of the investigation."
            : observed.desired_replicas === 0
                ? "Kubernetes was configured for zero replicas, so the deployment had no pods to serve requests."
                : "Kubernetes expected replicas, but none were available to serve requests.";
        const cause = observed.desired_replicas === 0
            ? "What changed the replica count is unverified. If there are upstream 502s, confirm the link with request logs or traces."
            : "The underlying cause and its link to the reported symptom remain unverified. Check deployment events and request traces.";
        panel.replaceChildren(text("p", heading), text("p", impact), text("p", cause));
        return;
    }
    panel.textContent = diagnosis?.summary
        ?? (item.traffic_review?.summary || "No diagnosis recorded.");
}

function render(data) {
    const item = data.incident;
    element("report").textContent = item.report;
    element("incident-drafts").replaceChildren(...(data.drafts ?? []).map((draft) => {
        const link = text("a", `Draft PR #${draft.number}`);
        link.href = draft.url;
        link.target = "_blank";
        link.rel = "noopener noreferrer";
        const item = document.createElement("li");
        item.append(link);
        return item;
    }));
    element("investigation").textContent = `${item.closure ? "Closed" : "Open"} · Investigation status: ${item.status} · Service: ${item.affected_service}`;
    element("evidence").textContent = item.traffic_review
        ? `${item.traffic_review.summary}\nSource: ${item.traffic_review.source}`
        : JSON.stringify(item.evidence, null, 2);
    if (item.context_prompt) element("investigation").textContent += ` · ${item.context_prompt}`;
    renderModelUsage(item.model_usage);
    renderOperatorUsage(item.model_usage);
    updateOperationsForm();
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
    renderDiagnosis(item);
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
    element("approval").textContent = approval ? "Approved" : item.rca_markdown ? "Awaiting approval" : "No RCA yet";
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
    element("approve").disabled = true;
    element("feedback").textContent = "";
    try {
        await action();
    } catch (error) {
        element("incident").hidden = true;
        element("feedback").textContent = error.message;
    } finally {
        busy = false;
        element("approve").disabled = false;
    }
}

function openIncident(id) {
    return run(async () => {
        const item = await api(`/console/incidents/${encodeURIComponent(id)}`);
        openedId = id;
        renderProposal(null);
        element("change-text").value = "";
        element("proposal-feedback").textContent = "";
        render(item);
        document.querySelectorAll("[data-incident-id]").forEach((button) =>
            button.setAttribute("aria-current", String(button.dataset.incidentId === id)));
        element("incident-detail-title").focus();
        element("incident").scrollIntoView({block: "start"});
    });
}

element("approve").addEventListener("click", () => run(async () => {
    await api(`/incidents/${openedId}/rca/approve`, "POST");
    render(await api(`/console/incidents/${openedId}`));
    element("feedback").textContent = "RCA approved.";
}));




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

function lockWorkspace() {
    credential = "";
    openedId = "";
    reviewerName = "";
    element("operator-workspace").hidden = true;
    element("operator-login").hidden = false;
    element("sign-out").hidden = true;
    element("workspace-meter").hidden = true;
    element("incident").hidden = true;
    element("recent-incidents").replaceChildren();
    element("operator-reset").click();
    element("history-reset").click();
    element("operator-usage").textContent = "";
}

function renderOperatorUsage(usage) {
    const budget = usage.output_budget;
    const cost = usage.inference_cost;
    const usd = cost.total_usd === null ? cost.status.replaceAll("_", " ") : `$${cost.total_usd}`;
    element("operator-usage").textContent =
        `Selected incident · Tokens measured: ${usage.measured_total_tokens ?? "unavailable"} · Output remaining: ${budget.remaining}/${budget.limit} · Estimated cost: ${usd}`;
}

let incidentOffset = 0;
let workspaceDraft = null;
let draftEnabled = false;
let demoLogin = false;

function renderWorkspaceUsage(usage) {
    const format = new Intl.NumberFormat();
    element("workspace-token-total").textContent = `${format.format(usage.input + usage.output)} measured tokens`;
    element("workspace-token-detail").textContent =
        `In ${format.format(usage.input)} · Out ${format.format(usage.output)}${usage.unknown_calls ? ` · ${usage.unknown_calls} incomplete calls` : ""}`;
}

async function refreshUsage() {
    const result = await api("/console/operations");
    renderWorkspaceUsage(result.token_usage);
}

async function refreshIncidents() {
    const session = credential;
    const data = await api(`/console/operations?offset=${incidentOffset}`);
    if (session !== credential) return;
    element("operator-identity").textContent = `${data.identity} · ${data.role} · Demo session`;
    renderWorkspaceUsage(data.token_usage);
    draftEnabled = data.draft_enabled;
    const reviewer = data.role === "reviewer";
    element("workspace-change").hidden = !reviewer;
    element("workspace-report").hidden = !reviewer;
    element("knowledge-write").hidden = !reviewer;
    element("incident-older").hidden = !data.has_more;
    element("incident-newer").hidden = incidentOffset === 0;
    element("recent-title").textContent = incidentOffset ? "Past incidents" : "Recent incidents";
    const slack = element("operator-slack");
    slack.hidden = !data.slack_url;
    if (data.slack_url) slack.href = data.slack_url;
    else slack.removeAttribute("href");
    element("recent-incidents").replaceChildren(...data.incidents.map((incident) => {
        const item = document.createElement("li");
        const button = text("button", incident.report);
        button.type = "button";
        button.dataset.incidentId = incident.id;
        button.setAttribute("aria-current", String(incident.id === openedId));
        const rca = incident.rca === "none" ? "No RCA" : `RCA ${incident.rca}`;
        button.append(text("small", `${incident.service} · ${incident.lifecycle === "closed" ? "Closed" : "Open"} · ${rca}`));
        button.addEventListener("click", () => openIncident(incident.id));
        item.append(button);
        return item;
    }));
    element("recent-status").textContent = data.incidents.length ? "" : "No incidents in this workspace yet.";
    return data.incidents;
}

element("operator-login").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = event.submitter;
    if (button.disabled) return;
    button.disabled = true;
    element("operator-login-status").textContent = "";
    const secret = element("operator-token").value.trim();
    const username = element("operator-name").value.trim();
    credential = demoLogin
        ? `Basic ${btoa(String.fromCharCode(...new TextEncoder().encode(`${username}:${secret}`)))}`
        : secret;
    element("operator-token").value = "";
    try {
        await refreshIncidents();
        if (!credential) return;
        element("operator-workspace").hidden = false;
        element("operator-login").hidden = true;
        element("sign-out").hidden = false;
        element("workspace-meter").hidden = false;
        updateOperationsForm();
        const ticket = new URLSearchParams(window.location.search).get("incident");
        if (ticket && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(ticket)) {
            await openIncident(ticket);
        }
    } catch (error) {
        lockWorkspace();
        element("operator-login-status").textContent = error.message;
    } finally {
        button.disabled = false;
    }
});

element("sign-out").addEventListener("click", () => window.location.reload());
element("refresh-incidents").addEventListener("click", async () => {
    try {
        await refreshIncidents();
    } catch (error) {
        element(credential ? "recent-status" : "operator-login-status").textContent = error.message;
    }
});

function updateOperationsForm() {
    element("operator-context").textContent = openedId
        ? `Using incident ${openedId}`
        : "Select an incident or ask for recent incidents.";
}

async function answerHistory(question, incidentId, history) {
    const normalized = question.normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
    if (/\b(last|latest|recent|ultim[oa]s?|recientes?)\b/.test(normalized) && /inciden|ultima vez|last time/.test(normalized)) {
        const {incidents} = await api("/console/operations");
        const filter = normalized.match(/\b(orders|inventory)\b/)?.[0];
        const statusCode = normalized.match(/\b[45][0-9]{2}\b/)?.[0];
        const count = Math.min(12, Number(normalized.match(/\b[1-9][0-9]?\b(?![0-9])/)?.[0])
            || (/\b(tres|three)\b/.test(normalized) ? 3 : /\b(last incident|ultimo incidente|ultima vez|last time)\b/.test(normalized) ? 1 : 5));
        const matches = (incidents ?? []).filter((item) =>
            (!filter || item.service === filter) && (!statusCode || item.report.includes(statusCode))
        ).slice(0, count);
        return {
            answer: matches.length
                ? matches.map((item) => `${item.report} · ${item.status} · ${item.id}`).join("\n")
                : "No matching incident in the recent list.",
            sources: [{label: "Saved incident records · up to 12 recent entries"}],
        };
    }
    if (!incidentId) return {answer: "Select an incident from the list first."};
    return api(`/console/incidents/${incidentId}/ask`, "POST", {question, history});
}

function bindAssistant(prefix, limit, ask) {
    const formId = `${prefix}-ask`;
    const inputId = `${prefix}-question`;
    const repliesId = `${prefix}-replies`;
    let turns = [];
    let generation = 0;
    element(`${prefix}-reset`).addEventListener("click", () => {
        generation++;
        turns = [];
        element(inputId).value = "";
        element(repliesId).replaceChildren();
    });
    element(formId).addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = event.submitter;
        const input = element(inputId);
        const question = input.value.trim();
        if (!question || button.disabled) return;
        const session = credential;
        const incidentId = openedId;
        const revision = generation;
        const context = turns.filter((turn) => prefix === "operator" || turn.incidentId === incidentId)
            .map(({question, answer}) => ({question, answer}));
        const entry = document.createElement("article");
        entry.append(text("strong", question));
        const reply = text("p", "Checking…");
        entry.append(reply);
        const replies = element(repliesId);
        replies.append(entry);
        while (replies.childElementCount > limit) replies.firstElementChild.remove();
        entry.scrollIntoView({block: "nearest"});
        button.disabled = true;
        try {
            const result = await ask(question, incidentId, context.slice(-(limit - 1)));
            if (session !== credential || generation !== revision) return;
            turns.push({question, answer: result.answer.slice(0, 600), incidentId});
            turns = turns.slice(-limit);
            reply.textContent = result.answer;
            for (const source of result.sources ?? []) entry.append(text("small", `Source: ${source.label}`));
            if (result.source) entry.append(text("small", `Source: ${result.source} · ${result.observed_at}`));
            if (result.model_usage && openedId === incidentId) {
                renderOperatorUsage(result.model_usage);
                renderModelUsage(result.model_usage);
            }
            input.value = "";
            refreshUsage().catch(() => {});
        } catch (error) {
            if (session === credential && generation === revision) {
                reply.textContent = error.message;
                const slack = element("operator-slack");
                if (prefix === "operator" && error.status === 403 &&
                    error.message.startsWith("To request an infrastructure change") && !slack.hidden) {
                    const link = text("a", "Open incident in Slack");
                    link.href = slack.href;
                    link.target = "_blank";
                    link.rel = "noopener noreferrer";
                    entry.append(link);
                }
            }
            else if (!credential) element("operator-login-status").textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
}

bindAssistant("operator", 4,
    (question, incidentId, history) => api("/console/operations/ask", "POST", {question, history}));
bindAssistant("history", 10, answerHistory);


fetch("/console/config", {cache: "no-store"}).then((response) => response.json()).then((config) => {
    demoLogin = Boolean(config.demo_login);
    element("demo-username").hidden = !demoLogin;
    element("operator-name").required = demoLogin;
    element("login-secret-label").textContent = demoLogin ? "Password" : "Access token";
}).catch(() => {
    element("operator-login-status").textContent = "Console configuration is unavailable.";
});

for (const [id, direction] of [["incident-older", 12], ["incident-newer", -12]]) {
    element(id).addEventListener("click", async () => {
        const previous = incidentOffset;
        incidentOffset += direction;
        try {
            await refreshIncidents();
        } catch (error) {
            incidentOffset = previous;
            element("recent-status").textContent = error.message;
        }
    });
}

function workspaceAction(formId, statusId, handler) {
    element(formId).addEventListener("submit", async (event) => {
        event.preventDefault();
        const button = event.submitter;
        if (button.disabled) return;
        button.disabled = true;
        const status = element(statusId);
        status.textContent = "Working…";
        try {
            await handler(status);
        } catch (error) {
            status.textContent = error.message;
        } finally {
            button.disabled = false;
        }
    });
}

workspaceAction("workspace-report", "recent-status", async () => {
    const result = await api("/console/reports", "POST", {report: element("workspace-report-text").value.trim()});
    element("workspace-report").reset();
    incidentOffset = 0;
    await refreshIncidents();
    await openIncident(result.incident_id);
});

workspaceAction("workspace-change", "workspace-change-status", async (status) => {
    workspaceDraft = null;
    element("workspace-draft").hidden = true;
    element("workspace-pr").hidden = true;
    element("workspace-change-preview").hidden = true;
    workspaceDraft = await api("/console/infrastructure", "POST", {request: element("workspace-change-text").value.trim()});
    element("workspace-change-diff").textContent = workspaceDraft.diff;
    element("workspace-change-preview").hidden = false;
    element("workspace-change-preview").open = true;
    element("workspace-draft").hidden = !draftEnabled;
    status.textContent = draftEnabled ? "Review the diff, then publish the draft PR." : "Preview saved. Draft publishing is disabled.";
    incidentOffset = 0;
    await refreshIncidents();
});

element("workspace-draft").addEventListener("click", async (event) => {
    const button = event.currentTarget;
    if (button.disabled || !workspaceDraft) return;
    button.disabled = true;
    const status = element("workspace-change-status");
    status.textContent = "Publishing draft PR…";
    try {
        const {incident_id, proposal_id} = workspaceDraft;
        const result = await api(`/console/infrastructure/${incident_id}/${proposal_id}/draft`, "POST");
        const link = element("workspace-pr");
        link.href = result.publication.url;
        link.textContent = `Open draft PR #${result.publication.number}`;
        link.hidden = false;
        button.hidden = true;
        status.textContent = "Draft PR published. Awaiting review in GitHub.";
    } catch (error) {
        status.textContent = error.message;
    } finally {
        button.disabled = false;
    }
});

workspaceAction("knowledge-write", "knowledge-status", async (status) => {
    const result = await api("/console/knowledge", "POST", {
        title: element("knowledge-policy-title").value.trim(), content: element("knowledge-content").value.trim(),
    });
    status.textContent = `Indexed ${result.chunks} sections. Reference: ${result.path}`;
    element("knowledge-write").reset();
});

workspaceAction("knowledge-search", "knowledge-results", async (status) => {
    const query = encodeURIComponent(element("knowledge-query").value.trim());
    const data = await api(`/console/knowledge?query=${query}`);
    status.replaceChildren(...data.results.map((item) => {
        const entry = document.createElement("article");
        entry.append(text("h3", item.title), text("small", `${item.source_type} · ${item.section} · ${item.path}`),
            text("p", item.content.slice(0, 900)));
        return entry;
    }));
    if (!data.results.length) status.textContent = "No knowledge entries found.";
});
