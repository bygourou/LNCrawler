"""The job lease's two numbers, shared by the supervisor and the job process.

``crawler_supervisor.py`` sets the lease from them without importing Django;
``lncrawler_api/services/job_lease.py`` renews it with them. A test keeps the supervisor's
claim SQL and these values in step.
"""

# How long a claim holds a job without a renew. Shorter than one allowed source read
# (301 s), so the job process's renewing thread is the lease's only safety.
LEASE_SECONDS = 300

# The job process renews this often: five chances to renew before a transient failure
# would matter.
RENEW_EVERY_SECONDS = 60
