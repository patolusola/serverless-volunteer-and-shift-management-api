// Copy to config.js for local testing. In production, GitHub Actions generates
// config.js from `terraform output` on every deploy (config.js is git-ignored).
window.APP_CONFIG = {
    API_URL: 'https://xxxxxxxxxx.execute-api.eu-west-2.amazonaws.com',
    COGNITO_DOMAIN: 'https://shift-manager-123456789012.auth.eu-west-2.amazoncognito.com',
    COGNITO_CLIENT_ID: 'xxxxxxxxxxxxxxxxxxxxxxxxxx',
    REDIRECT_URI: 'https://dxxxxxxxxxxxxx.cloudfront.net/',
};
