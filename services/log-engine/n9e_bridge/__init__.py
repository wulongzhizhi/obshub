"""Nightingale (n9e) integration bridge for yxl-slim.

Replaces yxl's standalone Cookie Session / Casbin / department RBAC with:
1. Trusted gateway header authentication from Nightingale (JWT/SSO + BusiGroup)
2. Automatic ES Index Pattern / Datasource synchronization back to Nightingale
"""
