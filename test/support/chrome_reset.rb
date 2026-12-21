require "capybara/selenium/driver"

# Capybara 3.40.0 (the latest release) ends every test by asking Chrome to
# clear storage for the origin "*". Chrome 159 rejects that as "not a valid
# URL", so every system test errors in teardown. Cookies are the only storage
# the reset needs to clear here, so clear them directly.
module ChromeStorageReset
  def execute_cdp(cmd, params = {})
    if cmd == "Storage.clearDataForOrigin" && params[:origin] == "*"
      super("Storage.clearCookies")
    else
      super
    end
  end
end

Capybara::Selenium::Driver::ChromeDriver.prepend(ChromeStorageReset)
