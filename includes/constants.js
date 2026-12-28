// Shared constants available to every SQLX file as ${constants.x}
const ORDER_STATUS_COMPLETE = "COMPLETE";
const CURRENCY = "USD";

// Returns the landing dataset for the current compilation (overridable per env).
function landingDataset() {
  return dataform.projectConfig.vars.landing_dataset;
}

module.exports = {
  ORDER_STATUS_COMPLETE,
  CURRENCY,
  landingDataset
};
