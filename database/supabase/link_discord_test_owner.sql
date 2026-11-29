-- Review before running. Open the SQL Editor in ai-spending-behavior-test
-- and independently verify the project reference in the Dashboard.
-- Replace the two placeholders inside the dollar quotes. No password is needed.
WITH settings AS (
    SELECT $email$REPLACE_WITH_TEST_AUTH_EMAIL$email$ AS owner_email,
           $discord$REPLACE_WITH_DISCORD_USER_ID$discord$ AS discord_id
), target AS (
    SELECT auth_user.id
    FROM auth.users AS auth_user
    JOIN settings ON auth_user.email = settings.owner_email
), candidate AS (
    SELECT (SELECT id FROM target) AS id, discord_id,
           owner_email = 'REPLACE_WITH_TEST_AUTH_EMAIL'
               OR discord_id = 'REPLACE_WITH_DISCORD_USER_ID' AS placeholders_remaining,
           discord_id ~ '^[1-9][0-9]{0,19}$'
               AND (length(discord_id) < 20
                    OR discord_id COLLATE "C" <= '18446744073709551615') AS valid_discord_id
    FROM settings
), link_check AS (
    SELECT c.*,
           own.discord_user_id AS existing_link,
           EXISTS (
               SELECT 1 FROM public.users AS other
               WHERE other.discord_user_id = c.discord_id AND other.id <> c.id
           ) AS claimed
    FROM candidate AS c
    LEFT JOIN public.users AS own ON own.id = c.id
), linked AS (
    INSERT INTO public.users AS profile (id, discord_user_id)
    SELECT id, discord_id
    FROM link_check
    WHERE id IS NOT NULL AND valid_discord_id AND NOT placeholders_remaining
      AND NOT claimed AND existing_link IS NULL
    ON CONFLICT (id) DO UPDATE
    SET discord_user_id = EXCLUDED.discord_user_id
    WHERE profile.discord_user_id IS NULL
    RETURNING 1
)
SELECT CASE
    WHEN placeholders_remaining THEN 'Replace both placeholders'
    WHEN NOT valid_discord_id THEN 'Invalid Discord user ID'
    WHEN id IS NULL THEN 'TEST Auth user not found'
    WHEN claimed THEN 'Discord ID already linked to another user'
    WHEN existing_link = discord_id THEN 'Already linked'
    WHEN existing_link IS NOT NULL THEN 'Profile has a different link'
    WHEN EXISTS (SELECT 1 FROM linked) THEN 'Linked'
    ELSE 'Link skipped'
END AS status
FROM link_check;
