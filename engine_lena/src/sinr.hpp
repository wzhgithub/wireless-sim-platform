// sinr.hpp — the SINR of a transport block, as 5G-LENA reports it and as the platform holds it.
//
// The DlDataSinr trace of the module reports a linear ratio of powers, averaged over the resource
// blocks a transport block occupied. It is not in decibels: a ratio of 100 is 20 dB, not 100 dB.
// The platform holds an SINR in decibels, so the conversion is made once, where the trace is read.

#pragma once

#include <cmath>
#include <limits>

namespace wsim_lena {

/// The decibels of an SINR given as a linear ratio.
///
/// Returns false, and leaves ``decibels`` alone, when there is no such value: a ratio that is not
/// positive, that is not a number, or that is the largest value a double can hold. The module
/// reports that last one when no resource block contributed to a transport block, and it stands
/// for no measurement rather than for one.
inline bool linear_sinr_to_db(double linear_sinr, double& decibels) {
  if (!std::isfinite(linear_sinr) || !(linear_sinr > 0.0) ||
      linear_sinr >= std::numeric_limits<double>::max()) {
    return false;
  }
  decibels = 10.0 * std::log10(linear_sinr);
  return std::isfinite(decibels);
}

}  // namespace wsim_lena
