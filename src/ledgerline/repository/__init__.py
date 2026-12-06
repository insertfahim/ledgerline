"""Data access. Functions take an ``AsyncSession`` and never commit: callers own the
transaction boundary (see ``ledgerline.service.uow``)."""
