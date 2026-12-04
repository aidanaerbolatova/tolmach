-- Optional private key path and port for an SSH host. Only the path is stored.
ALTER TABLE hosts ADD COLUMN identity_file TEXT;
ALTER TABLE hosts ADD COLUMN port INTEGER;
