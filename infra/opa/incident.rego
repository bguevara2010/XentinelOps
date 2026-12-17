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
    input.action in {"incident.read", "incident.ask"}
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
