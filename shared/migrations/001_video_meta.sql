ALTER TABLE videos
  ADD COLUMN content_type     VARCHAR(64)  NULL,
  ADD COLUMN size_bytes       BIGINT       NULL,
  ADD COLUMN hls_playlist_key VARCHAR(512) NULL,
  ADD COLUMN duration_sec     DOUBLE       NULL,
  ADD COLUMN width            INT          NULL,
  ADD COLUMN height           INT          NULL,
  ADD COLUMN renditions       VARCHAR(64)  NULL,
  ADD COLUMN error_message    TEXT         NULL,
  ADD COLUMN raw_deleted_at   TIMESTAMP    NULL,
  ADD COLUMN owner            VARCHAR(64)  NULL,
  ADD COLUMN visibility       VARCHAR(16)  NOT NULL DEFAULT 'private',
  ADD COLUMN updated_at       TIMESTAMP    NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP;
