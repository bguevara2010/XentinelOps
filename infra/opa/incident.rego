package xentinelops.incident

import rego.v1

default decision := {"allow": false, "reason": "action_not_permitted"}

valid_subject if {
    is_string(input.identity)
    input.identity != ""
    is_string(input.incident_id)
    input.incident_id != ""
}

decision := {"allow": true, "reason": "incident_read_role"} if {
    valid_subject
    input.role in {"viewer", "reviewer"}
    input.action in {"incident.read", "incident.ask", "operations.read"}
}

decision := {"allow": true, "reason": "rca_reviewer_role"} if {
    valid_subject
    input.role == "reviewer"
    input.action == "rca.approve"
}

decision := {"allow": false, "reason": "reviewer_required"} if {
    valid_subject
    input.role == "viewer"
    input.action == "rca.approve"
}

decision := {"allow": false, "reason": "chat_is_read_only"} if {
    valid_subject
    input.action == "incident.chat.write"
}

decision := {"allow": true, "reason": "infrastructure_preview_role"} if {
    valid_subject
    input.role == "reviewer"
    input.action in {"infra.propose", "infra.proposal.read"}
}

decision := {"allow": true, "reason": "independent_infrastructure_reviewer"} if {
    valid_subject
    input.role == "reviewer"
    input.action == "infra.approve"
    is_string(input.proposal_requester)
    input.proposal_requester != ""
    input.identity != input.proposal_requester
}

decision := {"allow": false, "reason": "independent_reviewer_required"} if {
    valid_subject
    input.role == "reviewer"
    input.action == "infra.approve"
    input.identity == input.proposal_requester
}

decision := {"allow": true, "reason": "approved_proposal_publisher"} if {
    valid_subject
    input.role == "reviewer"
    input.action == "infra.publish"
    input.identity == input.proposal_approver
}

decision := {"allow": true, "reason": "operations_reviewer"} if {
    valid_subject
    input.role == "reviewer"
    input.action in {"incident.create", "knowledge.write", "infra.draft"}
}
