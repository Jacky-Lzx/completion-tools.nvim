local M = {}

local required_base_tools = "^0.1.14"

function M.check()
  vim.health.start("completion-tools.nvim")
  if vim.fn.has("nvim-0.13.0") == 0 then
    vim.health.error("Neovim 0.13.0+ is required", { "Upgrade Neovim" })
    return
  end

  local ok, base_tools = pcall(require, "base_tools")
  if not ok then
    vim.health.error("Could not load base-tools.nvim:\n" .. tostring(base_tools), {
      "Install base-tools.nvim " .. required_base_tools,
    })
    return
  end

  local version = type(base_tools) == "table" and base_tools.version
  if type(version) ~= "string" or not vim.version.range(required_base_tools):has(version) then
    local found = type(version) == "string" and version or "no version reported"
    vim.health.error(("base-tools.nvim %s is required (found %s)"):format(required_base_tools, found), {
      "Install a compatible base-tools.nvim version",
    })
    return
  end

  vim.health.ok("base-tools.nvim " .. version .. " is compatible.")

  local issues = {}
  local function problem(level, message, advice)
    issues[#issues + 1] = { level = level, message = message, advice = advice }
  end

  local plugin = package.loaded.completion_tools
  local status = plugin and plugin.get_status()
  if not status or not status.configured then
    vim.health.info("Not configured; completion checks skipped.")
    return
  end

  for id, item in pairs(status.sources) do
    if not item.registered then
      problem(
        "warn",
        id .. ": configured source is not registered; completion is unavailable.",
        { "Register the source or remove it from sources" }
      )
    elseif item.status == "error" or item.status == "timeout" then
      problem(
        "warn",
        id
          .. ": "
          .. (item.status == "timeout" and "request deadline exceeded" or tostring(item.last_error))
          .. "; source results are unavailable.",
        { "Inspect :CompletionToolsInfo for the current source state" }
      )
    elseif item.client and item.client.last_error and not item.client.running then
      problem(
        "warn",
        id .. ": " .. item.client.last_error,
        { "Inspect :CompletionToolsCopilot status and authenticate if needed" }
      )
    end
  end

  table.sort(issues, function(a, b)
    if a.level ~= b.level then
      return a.level == "error"
    end
    return a.message < b.message
  end)

  for _, issue in ipairs(issues) do
    vim.health[issue.level](issue.message, issue.advice)
  end

  if #issues == 0 then
    vim.health.ok("Configured completion sources are available.")
  end
  vim.health.info("Details: :CompletionToolsInfo")
end

return M
