#!/usr/bin/env bash
# Automatic Goal resumption is not part of the current plugin workflow.
printf '%s\n' 'The persistent main-agent loop is retired; no Goal or agent was resumed.' 'Use the current host and explicit task continuation described in docs/operations.md.' >&2
exit 2
