# Facility compatibility

The shipped `slurm-cli-v1` adapter is **experimental, owner-managed**. Its protocol
and recovery behavior are integration-tested with a scheduler fixture; no real
facility submission is part of the automated suite or bundled preview.

| Backend | Implementation | Evidence / release status |
| --- | --- | --- |
| Installed local decay plugin | Real bounded Python computation | Tested through actual HTTP runner and analytic checks on Linux, macOS and Windows; [OS evidence](../adapters/runtime-capabilities.md#os-evidence-for-this-delivery) |
| Slurm CLI | Explicit profile, local staging, submit, query, cancel, collect | Fixture protocol tests; real site/version/allocation verification pending |
| NERSC SFAPI | Extension point | Not implemented or claimed available |
| DOE IRI | Extension point | No demo endpoint is treated as real facility evidence |

## Reviewed Slurm execution profile

Keep this definition on the owning endpoint. Choose actual site-approved values;
the following placeholders cannot authorize an allocation:

```json
{
  "stage_root": "/absolute/project/staging",
  "argv": ["/absolute/venv/bin/python", "-m", "markov.facility_entrypoint", "{input}", "{output}"],
  "profile": {
    "id": "reviewed-cpu",
    "name": "Reviewed CPU example",
    "facility": "YOUR_FACILITY",
    "cluster": "YOUR_CLUSTER",
    "account": "YOUR_APPROVED_ACCOUNT",
    "qos": "YOUR_APPROVED_QOS",
    "constraint": "cpu",
    "execution_profile_sha256": "",
    "max_nodes": 1,
    "max_walltime_seconds": 1800,
    "max_gpus_per_node": 0
  }
}
```

The local argv has separate `{input}` and `{output}` arguments. The trusted adapter
constructs a quoted script; shared requests never supply shell text. The example
entry point runs the installed analytic plugin. Existing programs need a reviewed
wrapper that reads the frozen input package and writes `result.json`, including
metric IDs and the observed environment fingerprint. Parallel launch belongs in
that reviewed argv profile.

```bash
markov studio facility-profile local-definition.json reviewed-definition.json
markov runner enroll --agent AGENT_ID --adapter slurm \
  --facility-definition reviewed-definition.json --profile .markov/slurm-runner.json
markov studio register-copy --root /absolute/project/staging \
  --label "Facility staging" --profile .markov/slurm-runner.json
markov studio pair SPACE_ID WORKING_COPY_ID \
  --action submit_job --action cancel_job --action publish_result
```

Local absolute paths and credentials remain in the private profile. Enrollment
publishes the execution-profile fingerprint, facility, cluster, account, QoS,
constraint and resource ceilings. This records the user's selection; it does not
prove that the site grants the account or allocation.

## Plan, submit and monitor

The campaign's `facility` field names the enrolled profile and exact nodes,
tasks-per-node, GPUs-per-node and walltime. Each run must reserve requested
node-hours and, for GPU jobs, requested GPU-hours. These are resource amounts, not
site billing units. Queue limits, actual allocation permission, launch environment
and site policy still apply at Slurm submission.

After the owner approves the exact campaign:

```bash
# Monitor already tracked jobs.
markov studio facility-monitor --profile .markov/slurm-runner.json --once

# Explicitly process approved facility work and continue monitoring.
markov studio facility-monitor --profile .markov/slurm-runner.json --allow-submit
```

The platform commits `submitting` intent before allowing the connector to invoke
`sbatch`. A local exclusive, fsynced intent file also fences duplicate submissions.
The operation ID is in the job name/comment. A timeout enters reconciliation;
missing accounting records never cause resubmission. `sacct` and `squeue` observations
must match the operation comment. Scheduler IDs are scoped by facility, cluster,
account and submission period.

The control client and job export use a limited environment; no Markov/model token
is supplied to the scientific process. This remains owner-managed execution, not
OS-enforced isolation. The code queries a specific cluster and uses explicit
`--account`, `--qos`, `--constraint`, node count, walltime and applicable GPU flags.

Monitoring depends on the enrolled runner, not a person's interactive Agent
conversation. Run it under a service-appropriate supervisor. The UI shows that
dependency and the age of the last observation. Charge coefficients and monetary
cost remain unknown unless explicitly observed.

## Cancellation and output

```bash
markov studio facility-cancel JOB_RECORD_ID
markov studio reconcile JOB_RECORD_ID --facility --outcome failed \
  --note "Recorded facility evidence establishing the operation outcome."
```

A cancel request or successful `scancel` command does not mean cancellation is
confirmed. Only a terminal scheduler observation, or an explicitly labeled owner
reconciliation, resolves it. Completion can win a race with cancellation. A
`completed` job with missing output records collection failure separately from
scheduler status. Revoked credentials may prevent platform-mediated cancellation;
use the site's direct interface and preserve the evidence in reconciliation.

The pilot gate [#38](https://github.com/cshjin/markov/issues/38) records the exact
site and Slurm version, identity/allocation, staging policy, authorized successful
job, failed output, cancellation and uncertain-submission evidence. Until that is
complete, this adapter is not a verified NERSC/IRI production integration.
