"""Clinical workflows: accounts & profiles, reception, patients, care documentation, orders,
emergency, scheduling, referrals, record sharing and the patient portal.

All workflow records live in the application database. The supplied hospital database stays
read-only: its historical records are read (never written) to build patient records and timelines,
and Query Studio keeps working on it unchanged.
"""
