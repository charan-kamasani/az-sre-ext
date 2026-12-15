"""What the CLI commands under test printed, for the tests that run them through the real Azure CLI."""


def notices(errors):
    """What a CLI command logged, without the warning Azure CLI gives in a test environment without its
    `azure.cli.command_modules` package, such as CI's."""
    return [line for line in errors.splitlines() if line != "No module named 'azure.cli.command_modules'"]
